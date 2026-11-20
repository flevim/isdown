"""Simulacro de caída real, de punta a punta.

    docker compose --profile simulacro up -d          # levanta el sitio de prueba "objetivo"
    docker compose exec web python -m pulso.simulacro  # corre el simulacro (unos 12 a 15 min)
    docker compose exec web python -m pulso.simulacro --completo   # agrega "sin respuesta"

Requiere PULSO_SIMULACRO_HOST=objetivo en .env (solo en el entorno de prueba). El simulacro:
1. agrega el servicio "Simulacro de isdown" apuntando al sitio de prueba y espera "Funciona";
2. lo pone en modo error y mide cuánto tarda Pulso en marcarlo "Caído" y abrir el incidente;
3. lo devuelve a la normalidad y mide cuánto tarda en volver a "Funciona" y cerrar el incidente;
4. simula un pico de reportes desde un mismo lugar y espera "Con problemas" con aviso de problema local;
5. (--completo) lo deja sin responder y espera "Caído".
Al final borra el servicio y todo lo que generó. Los avisos de Telegram salen normalmente.
"""
from __future__ import annotations

import argparse
import sys
import time

import httpx
from sqlalchemy import delete, select

from .config import get_settings
from .db import session_scope, utcnow
from .models import Incident, Region, Report, Service, ServiceState

SLUG = "simulacro"
ESPERA_MAX = 12 * 60


def modo(nombre: str) -> None:
    cfg = get_settings()
    r = httpx.post(f"http://{cfg.simulacro_host}:8080/_modo/{nombre}", headers={"X-Pulso-Token": cfg.checker_token},
                   timeout=10, trust_env=False)
    r.raise_for_status()


def estado() -> tuple[str, list[str], bool]:
    with session_scope() as s:
        svc = s.scalar(select(Service).where(Service.slug == SLUG))
        st = s.get(ServiceState, svc.id) if svc else None
        abierto = bool(svc and s.scalar(select(Incident.id).where(Incident.service_id == svc.id,
                                                                  Incident.ended_at.is_(None))))
        return (st.state if st else "desconocido"), (list(st.reasons) if st else []), abierto


def esperar(cond, descripcion: str) -> float | None:
    t0 = time.monotonic()
    ultimo = None
    while time.monotonic() - t0 < ESPERA_MAX:
        st, motivos, abierto = estado()
        if (st, abierto) != ultimo:
            print(f"   {int(time.monotonic() - t0):4d} s  estado={st}  incidente_abierto={abierto}")
            ultimo = (st, abierto)
        if cond(st, motivos, abierto):
            return time.monotonic() - t0
        time.sleep(5)
    print(f"   NO se cumplió en {ESPERA_MAX // 60} min: {descripcion}")
    return None


def preparar() -> None:
    cfg = get_settings()
    with session_scope() as s:
        vivas = [r for r in s.scalars(select(Region)) if r.last_seen_at]
        if not vivas:
            sys.exit("No hay sondas activas: levante sonda-a y sonda-b primero.")
        svc = s.scalar(select(Service).where(Service.slug == SLUG))
        if svc is None:
            svc = Service(slug=SLUG, name="Simulacro de isdown", category="Simulacro", country="CL",
                          url=f"http://{cfg.simulacro_host}:8080/", aliases=["simulacro"], edited_by_admin=True)
            s.add(svc)
        svc.active = True


def limpiar() -> None:
    """Borra el servicio de prueba y todo lo que generó (con SQL directo, sin el ORM)."""
    from .models import Aggregate5m, Check, Dependency, OfficialStatus

    try:
        modo("ok")
    except httpx.HTTPError:
        pass
    try:
        with session_scope() as s:
            sid = s.scalar(select(Service.id).where(Service.slug == SLUG))
            if sid is not None:
                for model in (Report, Incident, Check, Aggregate5m, Dependency, OfficialStatus, ServiceState):
                    s.execute(delete(model).where(model.service_id == sid))
                s.execute(delete(Service).where(Service.id == sid))
    except Exception as exc:  # que un error al limpiar no oculte el resultado
        print(f"Aviso: no se pudo limpiar del todo ({type(exc).__name__}); vuelva a correr el simulacro.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--completo", action="store_true", help="incluye el modo sin respuesta")
    a = ap.parse_args()
    if not get_settings().simulacro_host:
        sys.exit("Defina PULSO_SIMULACRO_HOST (por ejemplo, objetivo) y levante el perfil simulacro.")
    resultados: list[tuple[str, float | None, str]] = []
    try:
        modo("ok")
        preparar()
        print("1. Servicio de prueba agregado; esperando que las sondas lo vean funcionar…")
        t = esperar(lambda st, m, ab: st == "operativo", "ver el servicio funcionando")
        resultados.append(("Ver el servicio funcionando", t, "las sondas recogen servicios nuevos cada minuto"))
        if t is None:
            return

        print("2. Modo ERROR (503): ¿Pulso lo marca Caído y abre un incidente?")
        modo("error")
        t = esperar(lambda st, m, ab: st == "caido" and ab, "marcar Caído con incidente abierto")
        resultados.append(("Detectar la caída (Caído + incidente)", t, "2 de 3 revisiones fallidas en 2 ubicaciones"))

        print("3. Modo OK: ¿vuelve a Funciona y cierra el incidente?")
        modo("ok")
        t1 = esperar(lambda st, m, ab: st == "operativo", "volver a Funciona")
        resultados.append(("Volver a Funciona", t1, ""))
        t2 = esperar(lambda st, m, ab: st == "operativo" and not ab, "cerrar el incidente")
        resultados.append(("Cerrar el incidente", (t1 or 0) + (t2 or 0) if t2 is not None else None,
                           "se cierra tras 5 min sano, para no abrir y cerrar sin parar"))

        print("4. Pico de reportes desde Valparaíso: ¿Con problemas y aviso de problema local?")
        with session_scope() as s:
            svc = s.scalar(select(Service).where(Service.slug == SLUG))
            for i in range(9):
                s.add(Report(service_id=svc.id, kind="no_carga", ip_hash=f"simulacro-{i}-{time.time()}", ts=utcnow(),
                             country="CL", region="Valparaíso", city="Valparaíso"))
        t = esperar(lambda st, m, ab: st == "problemas" and any("problema local" in x for x in m),
                    "Con problemas con aviso de problema local")
        resultados.append(("Pico de reportes (Con problemas + local)", t, ""))
        with session_scope() as s:
            svc = s.scalar(select(Service).where(Service.slug == SLUG))
            s.execute(delete(Report).where(Report.service_id == svc.id))
        esperar(lambda st, m, ab: st == "operativo", "volver a Funciona tras los reportes")

        if a.completo:
            print("5. Modo SIN RESPUESTA: ¿lo marca Caído?")
            modo("sin_respuesta")
            t = esperar(lambda st, m, ab: st == "caido", "marcar Caído sin respuesta")
            resultados.append(("Detectar sitio sin respuesta", t, "cada revisión espera el tiempo límite"))
    finally:
        limpiar()
        print("\nResultado del simulacro")
        print("-" * 72)
        for nombre, t, nota in resultados:
            res = f"OK en {int(t // 60)} min {int(t % 60)} s" if t is not None else "FALLÓ"
            print(f"{nombre:42s} {res:18s} {nota}")
        print("-" * 72)
        print("Servicio de prueba y sus datos eliminados (si no hubo aviso arriba).")
        if any(t is None for _, t, _ in resultados):
            sys.exit(1)


if __name__ == "__main__":
    main()
