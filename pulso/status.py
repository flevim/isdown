"""Motor de estado: combina sondas, página oficial y reportes de usuarios en un estado por
servicio, abre/cierra incidentes y busca la causa común (proveedor) de caídas simultáneas.

Estados (de mejor a peor): operativo, mantenimiento, degradado, problemas, caido; y desconocido.

Reglas (deliberadamente conservadoras, porque la página es pública):
* Una región "falla" si al menos 2 de sus 3 últimas revisiones fallaron, incluida la más reciente.
  Fallar = DNS, tiempo agotado, conexión, TLS o HTTP 5xx. Un 403/429 ("bloqueado") NO es falla.
* caido      → fallan ≥ 2 regiones y al menos la mitad de las activas, o la página oficial
               declara caída mayor/crítica.
* problemas  → fallan 2 regiones (sin llegar a la mitad), o hay un pico de reportes, o una señal
               externa, o falla una sola red y aún no se observan respuestas desde dos redes.
               Con otras redes midiendo, el indicio de una red por sí solo no abre un incidente.
* degradado  → responden pero mucho más lento que su normal (3× la mediana de 24 h), visto desde
                al menos 2 ubicaciones (o desde la única que haya).
* desconocido→ sin datos; o el sitio nunca respondió bien a las sondas en 48 h; o falla siempre
               ante robots (≥ 95 % de fallas en 6 h). No es verificable y no se anuncia como caído.
Un incidente se abre al pasar a problemas/caído y se cierra tras N minutos sano.
"""
from __future__ import annotations

import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from zoneinfo import ZoneInfo

from . import breaker, evidencia
from .checker import FAIL_KINDS
from .config import get_settings
from .db import aware, utcnow
from .models import (Aggregate5m, Check, Dependency, Incident, OfficialStatus, PaymentStatus, ProbeState, Region,
                     Report, Service, ServiceState)
from . import sondas
from .sources.deps import PROVIDER_ALIASES, provider_name

RANK = {"desconocido": -1, "operativo": 0, "mantenimiento": 1, "degradado": 2, "problemas": 3, "caido": 4}
LABELS = {"operativo": "Funciona", "mantenimiento": "En mantenimiento", "degradado": "Lento",
          "problemas": "Con problemas", "caido": "Caído", "desconocido": "Sin datos"}
KIND_TEXT = {"dns": "el nombre no resuelve (DNS)", "timeout": "no responde a tiempo", "conexion": "rechaza la conexión",
             "tls": "error de certificado", "http_5xx": "error del servidor (5xx)",
             "contenido": "la página no tiene el contenido esperado", "mantenimiento": "el sitio está en mantenimiento",
             "otro": "error de red"}
CHILE = ZoneInfo("America/Santiago")
OFFICIAL_MAX_AGE = timedelta(minutes=8)
DETALLE_TIMEOUT = re.compile(r"sin respuesta en ([0-9]{1,3}) s( \(conexión\))?")
DESTINO_REDIRECCION = re.compile(r" en ([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,63})$", re.I)


def detalle_medicion(check: Check) -> str:
    """Datos públicos de la observación. El mensaje interno de la sonda nunca se muestra íntegro."""
    detail = check.detail or ""
    target = DESTINO_REDIRECCION.search(detail) if check.kind in FAIL_KINDS else None
    # Los errores DNS y de conexión pueden contener texto del sistema. Solo publicamos su tipo.
    if check.kind == "timeout":
        match = DETALLE_TIMEOUT.match(detail)
        if match:
            etapa = " al conectar" if match[2] else ""
            return f"Tiempo de espera agotado{etapa} ({match[1]} s)" + (f" en {target[1]}" if target else "")
    if check.kind in ("contenido", "mantenimiento"):
        return detail or KIND_TEXT.get(check.kind, "")
    if check.status_code and 100 <= check.status_code <= 599:
        text = f"HTTP {check.status_code}"
    else:
        text = KIND_TEXT.get(check.kind, "")
    return text + (f" en {target[1]}" if target else "")


@dataclass
class Evaluation:
    state: str
    reasons: list[str] = field(default_factory=list)
    regions: dict = field(default_factory=dict)
    reports_recent: int = 0
    spike: bool = False  # pico de reportes (para la línea de tiempo del incidente)
    n_down: int = 0      # ubicaciones que no responden
    responding_networks: int = 0
    unresolved_failure: bool = False
    regional_only: bool = False  # visible en el sitio sin abrir un incidente por sí sola


def active_regions(s: Session, now: datetime) -> list[str]:
    lim = now - timedelta(minutes=get_settings().region_alive_minutes)
    return [r.name for r in s.scalars(select(Region)) if r.last_seen_at and aware(r.last_seen_at) >= lim]


def _recent_checks(s: Session, now: datetime, window: timedelta) -> dict[int, dict[str, list[Check]]]:
    rows = s.scalars(select(Check).where(Check.ts >= now - window, Check.ts <= now).order_by(Check.ts.desc()))
    out: dict[int, dict[str, list[Check]]] = defaultdict(lambda: defaultdict(list))
    for c in rows:
        out[c.service_id][c.region].append(c)
    return out


MARGEN_COBERTURA = timedelta(minutes=5)  # tolerancia para decir que una sonda midió «toda» la ventana


def _hace_mas_de(minutos: int) -> str:
    return f"{minutos // 60} h" if minutos % 60 == 0 else f"{minutos} min"


def _historia_alcance(s: Session, now: datetime) -> dict[int, dict[str, tuple[datetime, datetime | None, datetime | None]]]:
    """{servicio: {región: (primera medición, última ok, última no ok)}} dentro de `divergencia_minutos`.

    UNA consulta agregada por ciclo: recorre por el índice de `ts` solo la ventana (≈60 min) y agrupa; no hay
    consultas por servicio. Vacío si la función está apagada (divergencia_minutos = 0)."""
    minutos = get_settings().divergencia_minutos
    if not minutos:
        return {}
    out: dict[int, dict[str, tuple[datetime, datetime | None, datetime | None]]] = defaultdict(dict)
    for sid, reg, primera, ultimo_ok, ultimo_fallo in s.execute(
            select(Check.service_id, Check.region, func.min(Check.ts), func.max(case((Check.kind == "ok", Check.ts))),
                   func.max(case((Check.kind != "ok", Check.ts))))
            .where(Check.ts >= now - timedelta(minutes=minutos), Check.ts <= now)
            .group_by(Check.service_id, Check.region)):
        out[sid][reg] = (aware(primera), aware(ultimo_ok) if ultimo_ok else None,
                         aware(ultimo_fallo) if ultimo_fallo else None)
    return out


MANTENER_OK = timedelta(minutes=10)  # para seguir «sin alcance» basta que las otras redes tengan un ok en este lapso


def regiones_sin_alcance(regions_alive: list[str], checks: dict[str, list[Check]], historia: dict | None,
                         now: datetime | None, networks: dict[str, str] | None, restringidas=(),
                         previas=frozenset()) -> tuple[set[str], int]:
    """Redes que fallan de forma sostenida un sitio que al menos 2 OTRAS redes ven bien.

    Una red está sin alcance si (a) todas sus sondas que miden el servicio fallan ahora, no tuvieron ninguna
    medición ok en la ventana y llevan midiendo en ella (no es falta de datos), y (b) hay ≥ 2 redes distintas
    que lo ven bien. Con histéresis: ENTRAR exige que esas 2 redes lleven estables (ninguna medición no ok en
    `divergencia_estable_minutos`); MANTENERSE (la región ya lo estaba en `previas`) exige solo que cada una tenga
    un ok en los últimos 10 min, así una falla suelta no la devuelve al consenso.
    `historia[región] = (primera, último ok, último no ok)`. Devuelve (regiones, redes que sí responden)."""
    cfg = get_settings()
    minutos = cfg.divergencia_minutos
    if not historia or not minutos or now is None:
        return set(), 0
    net = (lambda r: networks.get(r, r)) if networks else (lambda r: r)
    ventana = timedelta(minutes=minutos)
    estable = timedelta(minutes=cfg.divergencia_estable_minutos)
    por_red: dict[str, list[str]] = defaultdict(list)
    for r in regions_alive:
        if checks.get(r) and r not in restringidas:
            por_red[net(r)].append(r)

    def sin_fallos(r: str) -> bool:
        h = historia.get(r)
        return bool(h) and (not estable or h[2] is None or h[2] < now - estable)

    def ok_reciente(r: str) -> bool:
        h = historia.get(r)
        return bool(h and h[1] and h[1] >= now - MANTENER_OK)

    responden = {n for n, rs in por_red.items() if any(checks[r][0].kind == "ok" for r in rs)}
    para_entrar = {n for n in responden if all(sin_fallos(r) for r in por_red[n])}
    para_mantener = {n for n, rs in por_red.items() if any(ok_reciente(r) for r in rs)}

    def sostenida(r: str) -> bool:
        h = historia.get(r)
        if not h or checks[r][0].kind not in FAIL_KINDS:
            return False
        return (h[1] is None or h[1] < now - ventana) and h[0] <= now - ventana + MARGEN_COBERTURA

    fuera: set[str] = set()
    usadas = 0
    for n, rs in por_red.items():
        if n in responden or not all(sostenida(r) for r in rs):
            continue
        buenas = para_mantener if all(r in previas for r in rs) else para_entrar
        buenas = buenas - {n}
        if len(buenas) >= 2:
            fuera.update(rs)
            usadas = max(usadas, len(buenas))
    return fuera, usadas


def official_fresh(row: OfficialStatus | None, now: datetime) -> bool:
    return bool(row and row.fetched_at and timedelta(0) <= now - aware(row.fetched_at) <= OFFICIAL_MAX_AGE)


def _sustained_failure(checks: dict, regions: list[str], started: datetime, now: datetime,
                       delay: timedelta, gap: timedelta, networks: dict[str, str]) -> bool:
    confirmed = set()
    for region in regions:
        samples = checks.get(region, [])
        if not samples:
            continue
        latest = aware(samples[0].ts)
        if now - latest > gap or latest - started < delay:
            continue
        prev = now
        for check in samples:
            ts = aware(check.ts)
            if check.kind not in FAIL_KINDS or prev - ts > gap:
                break
            if latest - ts >= delay:
                confirmed.add(networks.get(region) or region)
                break
            prev = ts
    return len(confirmed) >= 2


def _alert_ready(inc: Incident, now: datetime, ready: bool) -> None:
    inc.alert_checked_at = now if ready else None
    if ready and inc.alert_ready_at is None:
        inc.alert_ready_at = now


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
                     top_place: tuple[str, int, int] | None = None, external: list[str] | None = None,
                     networks: dict[str, str] | None = None, scopes: dict[str, set[int]] | None = None,
                     historia: dict | None = None, now: datetime | None = None,
                     sin_alcance_previas=frozenset(), no_independientes: set[str] | None = None) -> Evaluation:
    cfg = get_settings()
    ev = Evaluation("desconocido", reports_recent=reports)
    down, slow, up, restringidas, mantenimiento = [], [], [], [], []
    no_ind = no_independientes or set()
    # Una sonda con alcance explícito (Cloudflare) no se muestra ni cuenta en servicios que no mide.
    # (una sonda de respaldo solo aparece si realmente midió este servicio hace poco)
    regions_alive = [r for r in regions_alive if not scopes or r not in scopes or svc_id in scopes[r] or checks.get(r)]
    for reg in regions_alive:
        cs = checks.get(reg, [])
        if not cs:
            ev.regions[reg] = {"estado": "desconocido", "detalle": "sin revisiones recientes",
                               "independiente": reg not in no_ind}
            continue
        nfail = sum(1 for c in cs if c.kind in FAIL_KINDS)
        last = cs[0]
        # Un sitio que rechaza a la sonda (403, reto anti-robots, límite de tasa…) no dice nada de si
        # funciona: no cuenta ni como caída ni como disponibilidad, y su red no entra al consenso.
        evid = evidencia.de_medicion(last)
        if evid.restringida:
            restringidas.append(reg)
            ev.regions[reg] = {"estado": "restringido", "evidencia": evid.codigo, "detalle": evid.motivo
                               + (f" (HTTP {last.status_code})" if last.status_code else "")
                               + ("; conexión y certificado correctos" if evid.capa_red else ""),
                               "retry_after": evid.retry_after, "capa_red": bool(evid.capa_red),
                               "independiente": reg not in no_ind}
            continue
        if last.kind == "mantenimiento":
            mantenimiento.append(reg)
            ev.regions[reg] = {"estado": "mantenimiento", "independiente": reg not in no_ind,
                               "detalle": last.detail or "página de mantenimiento"}
            continue
        # La velocidad se mide solo con respuestas normales: un "bloqueado" (filtro a robots, bucle
        # de redirecciones) tarda distinto y no dice nada de cómo le va a una persona.
        lats = [c.latency_ms for c in cs if c.latency_ms is not None and c.kind == "ok"]
        # Caído: al menos 2 de las últimas revisiones fallaron Y la más reciente también. Si ya respondió
        # bien, la ubicación se da por recuperada sin esperar a que las fallas viejas salgan de la ventana.
        if last.kind in FAIL_KINDS:
            sustained = nfail >= 2 or len(cs) == len(regions_alive) == 1
            if sustained:
                down.append(reg)
            ev.regions[reg] = {"estado": "caido" if sustained else "problemas",
                               "detalle": detalle_medicion(last), "independiente": reg not in no_ind}
        else:
            med = statistics.median(lats) if lats else None
            is_slow = bool(med and latency_base and med > max(3 * latency_base, 3000))
            (slow if is_slow else up).append(reg)
            ev.regions[reg] = {"estado": "degradado" if is_slow else "operativo",
                               "latencia_ms": int(med) if med else None,
                               "detalle": last.detail, "independiente": reg not in no_ind}

    # El consenso cuenta redes, no nombres: dos sondas en la misma red valen una. Una red falla solo si
    # fallan todas sus sondas que midieron el servicio (si una responde, la red responde).
    net = (lambda r: networks.get(r, r)) if networks else (lambda r: r)
    # Red sin alcance: falla de forma sostenida un sitio que otras 2 redes ven bien (probable restricción por país
    # o por red). Sale del consenso como las restringidas: ni «caída», ni «Falla desde…», ni recuperación pendiente.
    independientes = [r for r in regions_alive if r not in no_ind]
    sin_alcance, n_responden = regiones_sin_alcance(independientes, checks, historia, now, networks, restringidas,
                                                       sin_alcance_previas)
    if sin_alcance:
        down, slow, up = ([r for r in lst if r not in sin_alcance] for lst in (down, slow, up))
        espera = _hace_mas_de(cfg.divergencia_minutos)
        for reg in sin_alcance:
            ev.regions[reg] = {"estado": "sin_alcance", "evidencia": evidencia.de_medicion(checks[reg][0]).codigo,
                               "detalle": f"No alcanza este sitio desde hace más de {espera}; otras {n_responden} redes sí. "
                                          f"Última medición: {detalle_medicion(checks[reg][0])}"}
    measured = [r for r in independientes if checks.get(r) and r not in restringidas and r not in sin_alcance]
    nets_alive = {net(r) for r in measured}
    nets_answering = {net(r) for r in measured if checks[r][0].kind == "ok"}
    nets_down = {net(r) for r in down if r not in no_ind} - nets_answering
    failing_regions = [r for r in down if r not in no_ind and net(r) in nets_down]
    nets_slow = {net(r) for r in slow if r not in no_ind} - {net(r) for r in up if r not in no_ind}
    nets_failed_now = {net(r) for r in measured if checks[r][0].kind in FAIL_KINDS}
    ev.responding_networks = len(nets_answering)
    ev.unresolved_failure = bool(nets_failed_now - nets_answering)
    n_alive = len(nets_alive)
    ind = official.indicator if official else "none"
    spike = reports >= max(cfg.report_min_spike, 4 * report_base + 1)
    ev.spike, ev.n_down = spike, len(nets_down)
    external = external or []
    strong = spike or bool(external)

    if n_alive == 0 and restringidas and ind == "none" and not strong:
        # El sitio contestó (un 403, un reto o un límite son respuestas del servidor): está alcanzable, aunque no
        # podamos verificar su contenido. Si fallara de verdad lo veríamos como timeout o 5xx, o en reportes y
        # fuentes oficiales. Se muestra como «funciona» con la verificación limitada, nunca como confirmación.
        ev.state = "operativo"
        net_ = (lambda r: networks.get(r, r)) if networks else (lambda r: r)
        redes_ok = {net_(r) for r in restringidas if ev.regions[r].get("capa_red")}
        if redes_ok:
            ev.reasons.append(f"Alcanzable desde {len(redes_ok)} {'red' if len(redes_ok) == 1 else 'redes'}: la conexión "
                              "y el certificado responden. El sitio protege su contenido, así que no se mide la página; "
                              "una caída se vería como falla de conexión, reportes o su página oficial.")
        else:
            ev.reasons.append("Responde, pero rechaza a nuestras sondas, así que no podemos verificar su contenido "
                              "(monitoreo restringido). Si fallara, lo veríamos por errores de conexión, reportes o su "
                              "página oficial.")
        return ev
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
    if down and not nets_down:
        if any(r in no_ind for r in down):
            ev.reasons.append(f"La sonda de borde {down[0]} no es independiente para este sitio: "
                              "comparte red con su CDN. No cuenta para confirmar una caída.")
        else:
            ev.reasons.append(f"La ubicación {down[0]} tuvo errores, pero otra sonda de su misma red responde. "
                              "Seguimos observando.")
    elif down:
        if len(nets_down) >= 2 and len(nets_down) * 2 >= n_alive:
            state = "caido"
            ev.reasons.append(f"No responde desde {len(nets_down)} de {n_alive} redes "
                              f"({', '.join(failing_regions)}).")
        elif len(nets_down) >= 2 or n_alive == 1:
            # Dos ubicaciones (sin llegar a la mitad), o la única sonda activa: problema confirmado.
            state = max(state, "problemas", key=RANK.get)
            ev.reasons.append(f"Falla desde {', '.join(failing_regions)}.")
        else:
            ev.reasons.append(f"Falla desde {', '.join(failing_regions)}. "
                              + ("El sitio responde desde otra red." if nets_answering - nets_down
                                 else "Aún estamos comprobando el acceso desde otras redes."))
    if spike:
        state = max(state, "problemas", key=RANK.get)
        ev.reasons.append(f"{reports} personas reportaron problemas en los últimos {cfg.report_window_minutes} min "
                          f"(lo normal es {report_base:.1f}).".replace(".", ",", 1))
        if top_place and top_place[2] >= cfg.report_min_spike and top_place[1] / top_place[2] >= 0.6:
            ev.reasons.append(f"La mayoría de los reportes ({top_place[1]} de {top_place[2]}) vienen de {top_place[0]}: "
                              "podría ser un problema local.")
    for text in external:
        state = max(state, "problemas", key=RANK.get)
        ev.reasons.append(text)
    # «Lento» necesita que lo confirmen al menos 2 ubicaciones (o que sea la única): una sola lenta
    # suele ser esa ruta o esa máquina cargada, no el servicio.
    if state == "operativo" and nets_slow and len(nets_slow) * 2 >= n_alive and (len(nets_slow) >= 2 or n_alive == 1):
        state = "degradado"
        ev.reasons.append("Responde, pero mucho más lento de lo normal.")
    if state == "operativo" and ind == "maintenance":
        state = "mantenimiento"
        ev.reasons.append("La empresa informa un mantenimiento en curso.")
    if ind == "minor" and official:
        ev.reasons.append("La página oficial informa problemas parciales"
                          + (f": {official.description}" if official.description else "") + ".")
    # Página de mantenimiento real (503 o 200 con marcador): no es una caída.
    if mantenimiento and state in ("operativo", "degradado"):
        redes_mant = {net(r) for r in mantenimiento}
        if len(redes_mant) >= n_alive:
            state = "mantenimiento"
            ev.reasons.append("El sitio muestra su página de mantenimiento.")
        else:
            ev.regional_only = True
            state = "problemas"
            ev.reasons.append(f"Mantenimiento desde {', '.join(mantenimiento)}; otras redes responden.")
    # Una sola red con falla sostenida no es una caída global, pero sí una falla parcial visible:
    # los visitantes de esa red la sufren. Se muestra en la ficha y no abre incidente global.
    if len(nets_down) == 1 and n_alive > 1 and state in ("operativo", "degradado"):
        ev.regional_only = True
        state = "problemas"
    if state == "operativo" and not ev.reasons:
        if ev.unresolved_failure:
            ev.reasons.append("Una revisión reciente falló. Estamos repitiendo la medición.")
        elif ev.responding_networks:
            ev.reasons.append(f"Responde con normalidad desde {ev.responding_networks} "
                              f"{'red' if ev.responding_networks == 1 else 'redes'}.")
        else:
            ev.reasons.append("Las sondas recibieron respuestas que impiden verificar la página.")
    if restringidas and state in ("operativo", "degradado"):
        ev.reasons.append(f"{len({net(r) for r in restringidas})} {'red no pudo' if len({net(r) for r in restringidas}) == 1 else 'redes no pudieron'} "
                          "medirlo porque el sitio rechaza a la sonda; eso no cuenta como evidencia.")
    if sin_alcance:
        redes = sorted({net(r) for r in sin_alcance})
        ev.reasons.append(f"{' y '.join(redes)} {'no alcanza' if len(redes) == 1 else 'no alcanzan'} este sitio desde hace "
                          f"más de {_hace_mas_de(cfg.divergencia_minutos)}, pero otras {n_responden} redes sí "
                          "(probable restricción por país o por red).")
    ev.state = state
    return ev


SOSPECHA_MIN_MEDIDOS = 15     # servicios medidos por la sonda para poder juzgarla
SOSPECHA_MIN_COMUNES = 10     # servicios en común con otras redes para comparar
SOSPECHA_FALLA_PROPIA = 0.30  # la sonda ve fallar al menos esta fracción…
SOSPECHA_FALLA_OTRAS = 0.05   # …mientras las otras redes ven fallar a lo más esta fracción


def sondas_sospechosas(checks: dict[int, dict[str, list[Check]]], regions: list[str], now: datetime,
                       gap: timedelta) -> dict[str, str]:
    """Sondas que ven fallar muchos servicios que las otras redes ven funcionando.

    Regla determinista y reevaluada en cada ciclo (se recupera sola). Si no hay otra red con la que
    comparar, no se marca: preferimos no perder cobertura en silencio. Devuelve {sonda: motivo}.
    """
    latest: dict[str, dict[int, bool]] = defaultdict(dict)
    for sid, by_region in checks.items():
        for region, samples in by_region.items():
            if region in regions and samples and now - aware(samples[0].ts) <= gap:
                latest[region][sid] = samples[0].kind in FAIL_KINDS
    out = {}
    for region in regions:
        mine = latest.get(region, {})
        if len(mine) < SOSPECHA_MIN_MEDIDOS:
            continue
        own_rate = sum(mine.values()) / len(mine)
        if own_rate < SOSPECHA_FALLA_PROPIA:
            continue
        my_net = sondas.red(region)
        others: dict[int, list[bool]] = defaultdict(list)
        for other in regions:
            if sondas.red(other) != my_net:
                for sid, failing in latest.get(other, {}).items():
                    if sid in mine:
                        others[sid].append(failing)
        if len(others) < SOSPECHA_MIN_COMUNES:
            continue
        # Una falla está corroborada si al menos otra red también la ve (caída masiva real).
        other_rate = sum(1 for v in others.values() if any(v)) / len(others)
        if other_rate <= SOSPECHA_FALLA_OTRAS:
            out[region] = (f"ve fallar el {own_rate:.0%} de {len(mine)} servicios; las otras redes, "
                           f"el {other_rate:.0%} de {len(others)} en común")
    return out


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


def _payment_incident(s: Session, svc: Service, row: PaymentStatus | None, inc: Incident | None,
                      now: datetime, close_delay: timedelta) -> tuple[int, int]:
    from .pagos import MAX_ANTIGUEDAD, PROVEEDORES

    provider = PROVEEDORES[svc.slug]
    fresh = row and timedelta(0) <= now - aware(row.fetched_at) <= MAX_ANTIGUEDAD
    component = row.components.get(provider["principal"]) if fresh else None
    if component == "major_outage":
        opened = int(inc is None)
        if inc is None:
            inc = Incident(service_id=svc.id, scope="pagos", started_at=now, peak_state="caido")
            s.add(inc)
        inc.summary = f"{provider['fuente']} informa una interrupción mayor en {provider['funciones'][provider['principal']]}."
        _hito(inc, now, "caido", "oficial", inc.summary, repetible=bool(inc.recovered_at))
        inc.recovered_at = None
        _alert_ready(inc, now, True)
        inc.alert_source = "oficial"
        return opened, 0
    if inc is None:
        return 0, 0
    _alert_ready(inc, now, False)
    if component != "operational":
        inc.recovered_at = None
        return 0, 0
    if inc.recovered_at is None:
        inc.recovered_at = now
        _hito(inc, now, "operativo", "recupera", "El proveedor volvió a informar que el componente está operativo.", True)
    if aware(row.fetched_at) - aware(inc.recovered_at) >= close_delay:
        inc.ended_at = now
        _hito(inc, now, "operativo", "cierre", "El proveedor sigue informando que el componente está operativo.")
        return 0, 1
    return 0, 0


def run(s: Session, now: datetime | None = None) -> dict:
    """Recalcula todos los estados. Devuelve un resumen."""
    from .pagos import PROVEEDORES

    cfg = get_settings()
    now = now or utcnow()
    alert_delay = timedelta(minutes=cfg.incident_alert_minutes)
    close_delay = timedelta(minutes=cfg.incident_close_minutes)
    sample_gap = timedelta(seconds=max(150, cfg.check_interval_seconds * 2 + 30))
    services = {svc.id: svc for svc in s.scalars(select(Service).where(Service.active.is_(True)))}
    alive = active_regions(s, now)
    checks = _recent_checks(s, now, max(timedelta(minutes=8), alert_delay + 2 * sample_gap))
    # Solo votan las sondas en modo "consenso", sin autodiagnóstico fallido y que no estén sospechosas.
    regions = [r for r in alive if sondas.vota(r)]
    probes = {row.name: row for row in s.scalars(select(ProbeState))}
    diag = {r: (row.heartbeat or {}).get("autodiagnostico") for r, row in probes.items()}
    regions = [r for r in regions if (diag.get(r) or {}).get("ok") is not False]
    suspects = sondas_sospechosas(checks, regions, now, sample_gap)
    regions = [r for r in regions if r not in suspects]
    networks = {r: sondas.red(r) for r in alive}
    net = (lambda r: networks.get(r, r))
    scopes = sondas.alcance_ids(s)
    cdns = {d.service_id: d.provider_key for d in s.scalars(select(Dependency).where(Dependency.kind == "cdn"))}
    lat_base, fail6 = _baselines(s, now)
    reports, rep_base = _report_counts(s, now)
    officials = {o.service_id: o for o in s.scalars(select(OfficialStatus))
                 if o.service_id in services and services[o.service_id].slug not in PROVEEDORES
                 and official_fresh(o, now)}
    payments = {row.service_id: row for row in s.scalars(select(PaymentStatus))}
    ever_ok = _ever_ok(s, now)
    historia = _historia_alcance(s, now)  # una sola consulta agregada por ciclo
    # Histéresis: regiones que el ciclo anterior (reciente) ya dejó «sin alcance».
    previas = {st.service_id: {r for r, info in (st.regions or {}).items() if info.get("estado") == "sin_alcance"}
               for st in s.scalars(select(ServiceState)) if st.updated_at and now - aware(st.updated_at) <= MANTENER_OK}
    places = _report_top_place(s, now)
    from .senales import texts_by_service  # evita import circular

    external = texts_by_service(s, services.values(), now)

    pausados = breaker.abiertos(s)
    # Una sonda en pausa por el breaker no mide a propósito: su última evidencia sigue valiendo mientras dure
    # la pausa (que es corta). Sin esto, pausar un sitio que nos rechaza lo dejaría «sin datos».
    ultimas_en_pausa = breaker.ultimas_mediciones(s, pausados, now)
    evals: dict[int, Evaluation] = {}
    for sid in services:
        recent = {region: [c for c in rows[:3] if now - aware(c.ts) <= timedelta(minutes=8)]
                  for region, rows in checks.get(sid, {}).items() if now - aware(rows[0].ts) <= sample_gap}
        for (psid, preg), ultima in ultimas_en_pausa.items():
            if psid == sid and preg in regions and not recent.get(preg):
                recent[preg] = [ultima]
        cdn = cdns.get(sid)
        no_ind = {r for r in regions if not sondas.independiente(r, cdn)}
        evals[sid] = evaluate_service(sid, regions, recent, officials.get(sid), reports.get(sid, 0),
                                      rep_base.get(sid, 0.0), lat_base.get(sid), fail6.get(sid),
                                      ever_ok=sid in ever_ok, top_place=places.get(sid), external=external.get(sid),
                                      networks=networks, scopes=scopes, historia=historia.get(sid), now=now,
                                      sin_alcance_previas=previas.get(sid) or frozenset(),
                                      no_independientes=no_ind)
    for sid, ev in evals.items():  # una sonda en pausa por restricciones no es una sonda caída
        for reg, info in ev.regions.items():
            row = pausados.get((sid, reg))
            if row and info.get("estado") == "desconocido":
                hasta = f" Se reintenta a las {aware(row.next_attempt_at).astimezone(CHILE):%H:%M}." if row.next_attempt_at else ""
                ev.regions[reg] = {"estado": "restringido", "evidencia": row.last_evidence or "ACCESS_RESTRICTED",
                                   "detalle": "En pausa: el sitio rechaza a la sonda de forma persistente." + hasta}
    causes = correlate(s, {k: "operativo" if v.regional_only else v.state for k, v in evals.items()},
                       services, officials)
    cause_of: dict[int, str] = {}
    for prov, sids in causes.items():
        for sid in sids:
            cause_of.setdefault(sid, prov)

    opened = closed = 0
    open_incidents = {(row.service_id, row.scope): row for row in
                      s.scalars(select(Incident).where(Incident.ended_at.is_(None)))}
    for sid, ev in evals.items():
        svc = services[sid]
        if svc.slug in PROVEEDORES:
            payment_opened, payment_closed = _payment_incident(
                s, svc, payments.get(sid), open_incidents.get((sid, "pagos")), now, close_delay)
            opened += payment_opened
            closed += payment_closed
        st = s.get(ServiceState, sid)
        if st is None:
            st = ServiceState(service_id=sid, state="desconocido", since=now)
            s.add(st)
        inc = open_incidents.get((sid, None))
        official_recovery = bool(inc and inc.alert_source == "oficial")
        required_networks = 2 if inc and inc.peak_state == "caido" else 1
        no_ind_sid = {r for r in regions if not sondas.independiente(r, cdns.get(sid))}
        recovery_nets = {
            net(reg) for reg, samples in recent.items()
            if reg in regions and reg not in no_ind_sid and len(samples) >= 3
            and all(c.kind == "ok" for c in samples[:3])
        }
        recovery_ok = len(recovery_nets) >= required_networks
        if (required_networks == 2 and not official_recovery
                and ev.state in ("operativo", "degradado", "mantenimiento")
                and (ev.responding_networks < required_networks or ev.unresolved_failure)):
            # La ficha refleja lo medido ahora; el incidente sigue abierto hasta tener 2 redes.
            # No convertimos un sitio que ya responde en «Con problemas» solo por la espera.
            ev.reasons.append("Recuperación en observación: falta confirmarla desde dos redes "
                              "independientes antes de cerrar el incidente.")
        if inc and not official_recovery and RANK[ev.state] < RANK["problemas"] and not recovery_ok:
            ev.reasons.append("Recuperación en observación: hacen falta 3 mediciones correctas "
                              "desde las redes requeridas.")
        cause = cause_of.get(sid)
        if cause:
            ev.reasons.append(f"Posible causa: {provider_name(cause)}, del que dependen otros servicios que también fallan.")
        previous_evaluation = aware(st.updated_at)
        if st.state != ev.state:
            st.since = now
        st.state, st.reasons, st.regions = ev.state, ev.reasons, ev.regions
        st.reports_recent, st.cause_provider, st.updated_at = ev.reports_recent, cause, now
        bad = RANK[ev.state] >= RANK["problemas"]
        # "Sin datos" no es estar sano: si las sondas dejan de reportar, el incidente sigue abierto.
        off = officials.get(sid)
        service_checks = checks.get(sid, {})
        if official_recovery:
            healthy = not bad and bool(off and off.indicator in ("none", "minor", "maintenance"))
        else:
            healthy = (ev.state in ("operativo", "degradado", "mantenimiento") and not ev.unresolved_failure
                       and ev.responding_networks >= required_networks and recovery_ok)
        previous_healthy = st.healthy_since if previous_evaluation and now - previous_evaluation <= sample_gap else None
        st.healthy_since = (previous_healthy or now) if healthy else None

        if bad:
            if inc is None and ev.regional_only:
                continue
            text = summarize(svc, ev, cause)
            if inc is None:
                inc = Incident(service_id=sid, started_at=now, peak_state=ev.state, cause_provider=cause,
                               summary=text, timeline=[{"ts": now.isoformat(), "estado": ev.state, "tipo": "inicio",
                                                        "texto": text}])
                s.add(inc)
                opened += 1
            else:
                if RANK[ev.state] > RANK[inc.peak_state]:
                    inc.peak_state = ev.state
                inc.cause_provider = inc.cause_provider or cause
                last = (inc.timeline or [{}])[-1]
                if last.get("estado") != ev.state:
                    _hito(inc, now, ev.state, "estado", text, repetible=True)
                inc.summary = text
            # Hitos en palabras simples, una vez por incidente.
            if ev.n_down >= 2:
                sintomas = "; ".join(f"{region}: {datos['detalle']}" for region, datos in ev.regions.items()
                                     if datos["estado"] == "caido" and datos["detalle"])
                _hito(inc, now, ev.state, "confirmado", f"Falla confirmada desde {ev.n_down} redes."
                      + (f" {sintomas}." if sintomas else ""))
            if ev.spike:
                _hito(inc, now, ev.state, "reportes",
                      f"Muchas personas empezaron a reportarlo ({ev.reports_recent} reportes recientes).")
            confirmed_official = bool(off and off.indicator in ("major", "critical"))
            ready = confirmed_official or (
                ev.state == "caido" and _sustained_failure(service_checks, regions, aware(inc.started_at), now,
                                                           alert_delay, sample_gap, networks))
            _alert_ready(inc, now, ready)
            if ready:
                inc.alert_source = "oficial" if confirmed_official else inc.alert_source or "sondas"
            inc.recovered_at = None
            if off and off.indicator in ("minor", "major", "critical"):
                _hito(inc, now, ev.state, "oficial", "La empresa reconoció el problema en su página de estado"
                      + (f": {off.description}" if off.description else "") + ".")
            if cause:
                _hito(inc, now, ev.state, "causa", f"Posible causa: {provider_name(cause)}, del que dependen otros "
                      "servicios que también fallan.")
        elif inc is not None:
            _alert_ready(inc, now, False)
            healthy_since = aware(st.healthy_since)
            if healthy_since is None:
                inc.recovered_at = None
                continue
            if aware(inc.recovered_at) != healthy_since:
                inc.recovered_at = healthy_since
                recovery_text = "La fuente oficial informa que terminó la falla mayor." if official_recovery else "Volvió a responder."
                _hito(inc, now, "operativo" if official_recovery else ev.state, "recupera", f"{recovery_text} "
                      f"Esperamos {cfg.incident_close_minutes} minutos para confirmar la recuperación.", repetible=True)
            verified_until = aware(off.fetched_at) if official_recovery else now
            if verified_until - healthy_since >= close_delay:
                inc.ended_at = now
                detail = "Recuperación confirmada por una nueva lectura oficial." if official_recovery else "Recuperación confirmada con mediciones recientes."
                _hito(inc, now, "operativo" if official_recovery else ev.state, "cierre", detail)
                closed += 1
    s.flush()
    counts = defaultdict(int)
    for ev in evals.values():
        counts[ev.state] += 1
    return {"regiones": regions, "estados": dict(counts), "incidentes_abiertos": opened, "incidentes_cerrados": closed,
            "causas": {k: len(v) for k, v in causes.items()}, "sospechosas": suspects,
            "observacion": sorted(r for r in alive if not sondas.vota(r)),
            "autodiagnostico": {r: v for r, v in diag.items() if v is not None},
            "redes": sorted({networks[r] for r in regions})}
