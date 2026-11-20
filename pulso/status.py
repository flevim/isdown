"""Motor de estado: combina sondas, página oficial y reportes de usuarios en un estado por
servicio, abre/cierra incidentes y busca la causa común (proveedor) de caídas simultáneas.

Estados (de mejor a peor): operativo, mantenimiento, degradado, problemas, caido; y desconocido.

Reglas (deliberadamente conservadoras, porque la página es pública):
* Una región "falla" si al menos 2 de sus 3 últimas revisiones (en 5 min) fallaron.
  Fallar = DNS, tiempo agotado, conexión, TLS o HTTP 5xx. Un 403/429 ("bloqueado") NO es falla.
* caido      → fallan ≥ 2 regiones y al menos la mitad de las activas, o la página oficial
               declara caída mayor/crítica.
* problemas  → fallan 2 regiones (sin llegar a la mitad), o hay un pico de reportes, o una señal
               externa, o solo hay 1 región activa y falla. Una sola región con errores, mientras
               las demás responden, NO cambia el estado (se anota y se sigue observando).
* degradado  → responden pero mucho más lento que su normal (3× la mediana de 24 h), visto desde
                al menos 2 ubicaciones (o desde la única que haya).
* desconocido→ sin datos; o el sitio nunca respondió bien a las sondas en 48 h; o falla siempre
               ante robots (≥ 95 % de fallas en 6 h). No es verificable y no se anuncia como caído.
Un incidente se abre al pasar a problemas/caído y se cierra tras N minutos sano.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .checker import FAIL_KINDS
from .config import get_settings
from .db import aware, utcnow
from .models import Aggregate5m, Check, Dependency, Incident, OfficialStatus, Region, Report, Service, ServiceState
from .sources.deps import PROVIDER_ALIASES, provider_name

RANK = {"desconocido": -1, "operativo": 0, "mantenimiento": 1, "degradado": 2, "problemas": 3, "caido": 4}
LABELS = {"operativo": "Funciona", "mantenimiento": "En mantenimiento", "degradado": "Lento",
          "problemas": "Con problemas", "caido": "Caído", "desconocido": "Sin datos"}
KIND_TEXT = {"dns": "el nombre no resuelve (DNS)", "timeout": "no responde a tiempo", "conexion": "rechaza la conexión",
             "tls": "error de certificado", "http_5xx": "error del servidor (5xx)", "otro": "error de red"}


@dataclass
class Evaluation:
    state: str
    reasons: list[str] = field(default_factory=list)
    regions: dict = field(default_factory=dict)
    reports_recent: int = 0
    spike: bool = False  # pico de reportes (para la línea de tiempo del incidente)
    n_down: int = 0      # ubicaciones que no responden


def active_regions(s: Session, now: datetime) -> list[str]:
    lim = now - timedelta(minutes=get_settings().region_alive_minutes)
    return [r.name for r in s.scalars(select(Region)) if r.last_seen_at and aware(r.last_seen_at) >= lim]


def _recent_checks(s: Session, now: datetime) -> dict[int, dict[str, list[Check]]]:
    # Ventana de 8 min: alcanza para 3 revisiones de una sonda que revisa cada 2 minutos.
    rows = s.scalars(select(Check).where(Check.ts >= now - timedelta(minutes=8)).order_by(Check.ts.desc()))
    out: dict[int, dict[str, list[Check]]] = defaultdict(lambda: defaultdict(list))
    for c in rows:
        lst = out[c.service_id][c.region]
        if len(lst) < 3:
            lst.append(c)
    return out


def _baselines(s: Session, now: datetime) -> tuple[dict[int, float], dict[int, float]]:
    """(mediana de latencia 24 h, tasa de fallas 6 h) por servicio, desde los agregados."""
    lat: dict[int, list[float]] = defaultdict(list)
    for sid, l in s.execute(select(Aggregate5m.service_id, Aggregate5m.latency_ms)
                            .where(Aggregate5m.bucket >= now - timedelta(hours=24), Aggregate5m.latency_ms.is_not(None))):
        lat[sid].append(l)
    fails = {sid: (f or 0) / c for sid, c, f in s.execute(
        select(Aggregate5m.service_id, func.sum(Aggregate5m.checks), func.sum(Aggregate5m.fails))
        .where(Aggregate5m.bucket >= now - timedelta(hours=6)).group_by(Aggregate5m.service_id)) if c and c >= 30}
    return {k: statistics.median(v) for k, v in lat.items() if len(v) >= 12}, fails


def _report_counts(s: Session, now: datetime) -> tuple[dict[int, int], dict[int, float]]:
    cfg = get_settings()
    win = timedelta(minutes=cfg.report_window_minutes)
    recent = dict(s.execute(select(Report.service_id, func.count()).where(Report.ts >= now - win)
                            .group_by(Report.service_id)).all())
    week = dict(s.execute(select(Report.service_id, func.count()).where(Report.ts >= now - timedelta(days=7),
                                                                        Report.ts < now - win)
                          .group_by(Report.service_id)).all())
    windows = (7 * 24 * 60) / cfg.report_window_minutes
    return recent, {k: v / windows for k, v in week.items()}


def _ever_ok(s: Session, now: datetime) -> set[int]:
    """Servicios que respondieron bien al menos una vez en las últimas 48 h."""
    ok = set(s.scalars(select(Check.service_id).where(Check.ts >= now - timedelta(hours=48),
                                                      Check.kind.not_in(FAIL_KINDS)).distinct()))
    ok |= set(s.scalars(select(Aggregate5m.service_id).where(Aggregate5m.bucket >= now - timedelta(hours=48),
                                                             Aggregate5m.fails < Aggregate5m.checks).distinct()))
    return ok


def _report_top_place(s: Session, now: datetime) -> dict[int, tuple[str, int, int]]:
    """Por servicio: (lugar con más reportes, sus reportes, total) en la ventana de reportes."""
    from .geo import Place

    win = now - timedelta(minutes=get_settings().report_window_minutes)
    rows = s.execute(select(Report.service_id, Report.country, Report.region, Report.city, func.count())
                     .where(Report.ts >= win).group_by(Report.service_id, Report.country, Report.region, Report.city)).all()
    by_sid: dict[int, list] = defaultdict(list)
    for sid, c, r, ci, n in rows:
        by_sid[sid].append((Place(c, r, ci).label, n))
    out = {}
    for sid, items in by_sid.items():
        total = sum(n for _, n in items)
        label, n = max(items, key=lambda x: x[1])
        if label:
            out[sid] = (label, n, total)
    return out


def evaluate_service(svc_id: int, regions_alive: list[str], checks: dict[str, list[Check]],
                     official: OfficialStatus | None, reports: int, report_base: float,
                     latency_base: float | None, fail_rate_6h: float | None, ever_ok: bool = True,
                     top_place: tuple[str, int, int] | None = None, external: list[str] | None = None) -> Evaluation:
    cfg = get_settings()
    ev = Evaluation("desconocido", reports_recent=reports)
    down, slow, up = [], [], []
    for reg in regions_alive:
        cs = checks.get(reg, [])
        if not cs:
            ev.regions[reg] = {"estado": "desconocido", "detalle": "sin revisiones recientes"}
            continue
        nfail = sum(1 for c in cs if c.kind in FAIL_KINDS)
        last = cs[0]
        # La velocidad se mide solo con respuestas normales: un "bloqueado" (filtro a robots, bucle
        # de redirecciones) tarda distinto y no dice nada de cómo le va a una persona.
        lats = [c.latency_ms for c in cs if c.latency_ms is not None and c.kind == "ok"]
        if nfail >= 2 or (len(cs) == 1 and nfail == 1 and len(regions_alive) == 1):
            down.append(reg)
            ev.regions[reg] = {"estado": "caido", "detalle": KIND_TEXT.get(last.kind, last.detail) if last.kind in FAIL_KINDS
                               else next((KIND_TEXT.get(c.kind, c.detail) for c in cs if c.kind in FAIL_KINDS), "")}
        else:
            med = statistics.median(lats) if lats else None
            is_slow = bool(med and latency_base and med > max(3 * latency_base, 3000))
            (slow if is_slow else up).append(reg)
            ev.regions[reg] = {"estado": "degradado" if is_slow else "operativo",
                               "latencia_ms": int(med) if med else None,
                               "detalle": "responde pero filtra robots" if last.kind == "bloqueado" else last.detail}

    n_alive = len([r for r in regions_alive if checks.get(r)])
    ind = official.indicator if official else "none"
    spike = reports >= max(cfg.report_min_spike, 4 * report_base + 1)
    ev.spike, ev.n_down = spike, len(down)
    external = external or []
    strong = spike or bool(external)

    if n_alive == 0 and ind == "none" and not strong:
        ev.reasons.append("Todavía no hay revisiones de las sondas.")
        return ev
    # Sitio que siempre falla ante robots: no se puede verificar (no se anuncia como caído).
    if fail_rate_6h is not None and fail_rate_6h >= 0.95 and ind in ("none", "minor") and not strong:
        ev.state = "desconocido"
        ev.reasons.append("Este sitio rechaza a nuestras sondas en forma permanente; no podemos verificarlo "
                          "automáticamente. Mire los reportes de usuarios.")
        return ev

    # Nunca lo vimos funcionar: puede ser un bloqueo a robots (p. ej. 503 de un antibots), no una caída.
    if down and not ever_ok and ind not in ("major", "critical") and not strong:
        ev.state = "desconocido"
        ev.reasons.append("Desde que empezamos a medirlo, este sitio no responde bien a nuestras sondas "
                          f"({ev.regions[down[0]]['detalle']}). Puede ser una protección contra robots: no lo "
                          "anunciamos como caído. Mire los reportes de usuarios.")
        return ev
    state = "operativo"
    if ind in ("major", "critical"):
        state = "caido"
        ev.reasons.append(f"La página de estado oficial informa una falla {'crítica' if ind == 'critical' else 'mayor'}"
                          f"{': ' + official.description if official and official.description else ''}.")
    if down:
        if len(down) >= 2 and len(down) * 2 >= n_alive:
            state = "caido"
            ev.reasons.append(f"No responde desde {len(down)} de {n_alive} ubicaciones ({', '.join(down)}).")
        elif len(down) >= 2 or n_alive == 1:
            # Dos ubicaciones (sin llegar a la mitad), o la única sonda activa: problema confirmado.
            state = max(state, "problemas", key=RANK.get)
            ev.reasons.append(f"Falla desde {', '.join(down)}" + ("" if n_alive == 1 else
                              f"; responde desde {n_alive - len(down)} {'ubicación' if n_alive - len(down) == 1 else 'ubicaciones'} más") + ".")
        else:
            # Una sola ubicación con errores y las demás responden: suele ser un problema de esa
            # ruta o un límite a robots. No cambia el estado público hasta que otra fuente lo
            # confirme (otra ubicación, reportes o la página oficial).
            ev.reasons.append(f"La ubicación {down[0]} tuvo errores, pero las demás responden. Seguimos observando.")
    if spike:
        state = max(state, "problemas", key=RANK.get)
        ev.reasons.append(f"{reports} personas reportaron problemas en los últimos {cfg.report_window_minutes} min "
                          f"(lo normal es {report_base:.1f}).")
        if top_place and top_place[2] >= cfg.report_min_spike and top_place[1] / top_place[2] >= 0.6:
            ev.reasons.append(f"La mayoría de los reportes ({top_place[1]} de {top_place[2]}) vienen de {top_place[0]}: "
                              "podría ser un problema local.")
    for text in external:
        state = max(state, "problemas", key=RANK.get)
        ev.reasons.append(text)
    # «Lento» necesita que lo confirmen al menos 2 ubicaciones (o que sea la única): una sola lenta
    # suele ser esa ruta o esa máquina cargada, no el servicio.
    if state == "operativo" and slow and len(slow) * 2 >= n_alive and (len(slow) >= 2 or n_alive == 1):
        state = "degradado"
        ev.reasons.append("Responde, pero mucho más lento de lo normal.")
    if state == "operativo" and ind == "maintenance":
        state = "mantenimiento"
        ev.reasons.append("La empresa informa un mantenimiento en curso.")
    if ind == "minor" and official:
        ev.reasons.append("La página oficial informa problemas parciales"
                          + (f": {official.description}" if official.description else "") + ".")
    if state == "operativo" and not ev.reasons:
        ev.reasons.append(f"Responde con normalidad desde {n_alive} {'ubicación' if n_alive == 1 else 'ubicaciones'}.")
    ev.state = state
    return ev


def correlate(s: Session, states: dict[int, str], services: dict[int, Service],
              officials: dict[int, OfficialStatus]) -> dict[str, list[int]]:
    """Proveedores que probablemente explican varias fallas simultáneas.

    Un proveedor es "causa probable" si su página oficial declara caída mayor/crítica, o si él
    mismo está caído, o si ≥ 3 servicios que dependen de él (y ≥ 30 % de ellos) están con problemas.
    Devuelve {proveedor: [servicios afectados]}.
    """
    deps: dict[str, set[int]] = defaultdict(set)
    for d in s.scalars(select(Dependency)):
        deps[d.provider_key].add(d.service_id)
        for alias in PROVIDER_ALIASES.get(d.provider_key, []):
            deps[alias].add(d.service_id)
    provider_svc = {svc.provider_key: sid for sid, svc in services.items() if svc.provider_key}
    out: dict[str, list[int]] = {}
    for prov, sids in deps.items():
        affected = sorted(sid for sid in sids if RANK.get(states.get(sid, "desconocido"), -1) >= RANK["problemas"]
                          and services.get(sid) and services[sid].provider_key != prov)
        if not affected:
            continue
        psid = provider_svc.get(prov)
        prov_down = psid is not None and (RANK.get(states.get(psid, ""), -1) >= RANK["problemas"] or
                                          (officials.get(psid) and officials[psid].indicator in ("major", "critical")))
        if prov_down or (len(affected) >= 3 and len(affected) / max(1, len(sids)) >= 0.3):
            out[prov] = affected
    return out


def summarize(svc: Service, ev: Evaluation, cause: str | None) -> str:
    base = f"{svc.name}: {LABELS[ev.state].lower()}. " + " ".join(ev.reasons)
    if cause:
        base += f" Posible causa común: {provider_name(cause)} (varios servicios que dependen de él fallan a la vez)."
    return base.strip()


def _hito(inc: Incident, now: datetime, estado: str, tipo: str, texto: str, repetible: bool = False) -> None:
    """Agrega un hito a la línea de tiempo del incidente (sin repetir los que van una sola vez)."""
    tl = list(inc.timeline or [])
    if not repetible and any(e.get("tipo") == tipo for e in tl):
        return
    inc.timeline = [*tl, {"ts": now.isoformat(), "estado": estado, "tipo": tipo, "texto": texto}]


def run(s: Session, now: datetime | None = None) -> dict:
    """Recalcula todos los estados. Devuelve un resumen."""
    cfg = get_settings()
    now = now or utcnow()
    services = {svc.id: svc for svc in s.scalars(select(Service).where(Service.active.is_(True)))}
    regions = active_regions(s, now)
    checks = _recent_checks(s, now)
    lat_base, fail6 = _baselines(s, now)
    reports, rep_base = _report_counts(s, now)
    officials = {o.service_id: o for o in s.scalars(select(OfficialStatus))}
    ever_ok = _ever_ok(s, now)
    places = _report_top_place(s, now)
    from .senales import texts_by_service  # evita import circular

    external = texts_by_service(s, services.values(), now)

    evals: dict[int, Evaluation] = {}
    for sid in services:
        evals[sid] = evaluate_service(sid, regions, checks.get(sid, {}), officials.get(sid), reports.get(sid, 0),
                                      rep_base.get(sid, 0.0), lat_base.get(sid), fail6.get(sid),
                                      ever_ok=sid in ever_ok, top_place=places.get(sid), external=external.get(sid))
    causes = correlate(s, {k: v.state for k, v in evals.items()}, services, officials)
    cause_of: dict[int, str] = {}
    for prov, sids in causes.items():
        for sid in sids:
            cause_of.setdefault(sid, prov)

    opened = closed = 0
    events: list[dict] = []  # para avisar al operador (Telegram) después de guardar
    for sid, ev in evals.items():
        svc = services[sid]
        st = s.get(ServiceState, sid)
        if st is None:
            st = ServiceState(service_id=sid, state="desconocido", since=now)
            s.add(st)
        cause = cause_of.get(sid)
        if cause:
            ev.reasons.append(f"Posible causa: {provider_name(cause)}, del que dependen otros servicios que también fallan.")
        if st.state != ev.state:
            st.since = now
        st.state, st.reasons, st.regions = ev.state, ev.reasons, ev.regions
        st.reports_recent, st.cause_provider, st.updated_at = ev.reports_recent, cause, now
        bad = RANK[ev.state] >= RANK["problemas"]
        # "Sin datos" no es estar sano: si las sondas dejan de reportar, el incidente sigue abierto.
        healthy = ev.state in ("operativo", "degradado", "mantenimiento")
        st.healthy_since = (st.healthy_since or now) if healthy else None

        inc = s.scalar(select(Incident).where(Incident.service_id == sid, Incident.ended_at.is_(None)))
        if bad:
            text = summarize(svc, ev, cause)
            if inc is None:
                inc = Incident(service_id=sid, started_at=now, peak_state=ev.state, cause_provider=cause,
                               summary=text, timeline=[{"ts": now.isoformat(), "estado": ev.state, "tipo": "inicio",
                                                        "texto": text}])
                s.add(inc)
                opened += 1
                events.append({"tipo": "abierto", "servicio": svc.name, "slug": svc.slug, "estado": ev.state,
                               "texto": text})
            else:
                if RANK[ev.state] > RANK[inc.peak_state]:
                    inc.peak_state = ev.state
                    events.append({"tipo": "empeora", "servicio": svc.name, "slug": svc.slug, "estado": ev.state,
                                   "texto": text})
                inc.cause_provider = inc.cause_provider or cause
                last = (inc.timeline or [{}])[-1]
                if last.get("estado") != ev.state:
                    _hito(inc, now, ev.state, "estado", text, repetible=True)
                inc.summary = text
            # Hitos en palabras simples, una vez por incidente.
            if ev.n_down >= 2:
                _hito(inc, now, ev.state, "confirmado", f"Confirmado desde {ev.n_down} ubicaciones: no responde.")
            if ev.spike:
                _hito(inc, now, ev.state, "reportes",
                      f"Muchas personas empezaron a reportarlo ({ev.reports_recent} reportes recientes).")
            off = officials.get(sid)
            if off and off.indicator in ("minor", "major", "critical"):
                _hito(inc, now, ev.state, "oficial", "La empresa reconoció el problema en su página de estado"
                      + (f": {off.description}" if off.description else "") + ".")
            if cause:
                _hito(inc, now, ev.state, "causa", f"Posible causa: {provider_name(cause)}, del que dependen otros "
                      "servicios que también fallan.")
        elif inc is not None and healthy and not (st.healthy_since and now - aware(st.healthy_since) >= timedelta(minutes=cfg.incident_close_minutes)):
            if (inc.timeline or [{}])[-1].get("tipo") != "recupera":
                _hito(inc, now, ev.state, "recupera", f"Volvió a responder. Esperamos {cfg.incident_close_minutes} "
                      "minutos para confirmar que se normalizó.", repetible=True)
        elif inc is not None and st.healthy_since and now - aware(st.healthy_since) >= timedelta(minutes=cfg.incident_close_minutes):
            inc.ended_at = now
            _hito(inc, now, "operativo", "cierre", f"{svc.name} volvió a funcionar con normalidad.")
            closed += 1
            events.append({"tipo": "cerrado", "servicio": svc.name, "slug": svc.slug, "estado": ev.state,
                           "minutos": int((now - aware(inc.started_at)).total_seconds() // 60)})
    s.flush()
    counts = defaultdict(int)
    for ev in evals.values():
        counts[ev.state] += 1
    return {"regiones": regions, "estados": dict(counts), "incidentes_abiertos": opened, "incidentes_cerrados": closed,
            "causas": {k: len(v) for k, v in causes.items()}, "eventos": events}
