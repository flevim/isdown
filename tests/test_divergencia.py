"""Red «sin alcance»: una red que falla de forma sostenida un sitio que otras 2 redes ven bien sale del consenso."""
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import event, select

from pulso import evidencia, sondas, status
from pulso.config import get_settings
from pulso.db import get_engine, session_scope, utcnow
from pulso.models import Check, Incident, ProbeBreaker, Region, Service
from pulso.web.app import app
from test_evidencia import REDES, medir
from test_status import mk_service, regions, seen_ok, state_of


def _fallar(s, svc, region, hasta_min, desde_min=0, paso=2, kind="timeout"):
    for m in range(desde_min, hasta_min + 1, paso):
        medir(s, svc, region, kind, minutos=m)


def _escenario(monkeypatch, cf, santiago="ok", hogar="ok", slug="esval", nombres=("santiago", "santiago-hogar", "cloudflare"),
               redes=REDES, extra=None):
    """cf = (hasta_min, ok_hace_min | None): cloudflare falla desde ahora hasta `hasta_min` minutos atrás."""
    monkeypatch.setattr(get_settings(), "alert_probe_networks", redes)
    with session_scope() as s:
        svc = mk_service(s, slug)
        regions(s, *nombres)
        seen_ok(s, svc)
        hasta, ok_hace = cf
        _fallar(s, svc, "cloudflare", hasta)
        if ok_hace is not None:
            medir(s, svc, "cloudflare", "ok", 200, minutos=ok_hace)
        for reg, kind in (("santiago", santiago), ("santiago-hogar", hogar)):
            if reg in nombres:
                for m in range(3):
                    medir(s, svc, reg, kind, minutos=m)
        if extra:
            extra(s, svc)
        status.run(s)
        st = state_of(s, svc)
        return st.state, st.reasons, st.regions


def test_red_que_falla_una_hora_mientras_otras_dos_ven_bien_queda_sin_alcance(monkeypatch):
    estado, motivos, regiones = _escenario(monkeypatch, (70, None))
    assert estado == "operativo"
    assert not any("Falla desde" in m or "recuperación" in m for m in motivos)
    assert any("cloudflare no alcanza este sitio desde hace más de 1 h, pero otras 2 redes sí "
               "(probable restricción por país o por red)." in m for m in motivos)
    assert regiones["cloudflare"]["estado"] == "sin_alcance" and "otras 2 redes" in regiones["cloudflare"]["detalle"]
    assert evidencia.resumen(regiones, sondas.red)["nivel"] == "confirmado"


def test_una_falla_mas_corta_que_la_ventana_sigue_siendo_falla_desde(monkeypatch):
    estado, motivos, regiones = _escenario(monkeypatch, (30, None))
    assert any("Falla desde cloudflare" in m for m in motivos) and not any("no alcanza" in m for m in motivos)
    assert regiones["cloudflare"]["estado"] == "caido"


def test_una_medicion_ok_dentro_de_la_ventana_la_mantiene_en_el_consenso(monkeypatch):
    estado, motivos, regiones = _escenario(monkeypatch, (70, 40))
    assert regiones["cloudflare"]["estado"] != "sin_alcance" and any("Falla desde cloudflare" in m for m in motivos)


def test_con_una_sola_otra_red_ok_no_se_declara_sin_alcance(monkeypatch):
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), nombres=("santiago", "cloudflare"))
    assert regiones["cloudflare"]["estado"] == "caido" and not any("no alcanza" in m for m in motivos)


def test_dos_de_tres_redes_caidas_no_es_sin_alcance(monkeypatch):
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), hogar="timeout")
    assert all(r["estado"] != "sin_alcance" for r in regiones.values())
    assert estado == "caido"


def test_caida_real_en_las_tres_redes_sigue_siendo_caido(monkeypatch):
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), santiago="timeout", hogar="timeout")
    assert estado == "caido" and not any(r["estado"] == "sin_alcance" for r in regiones.values())


def test_sin_historia_suficiente_no_es_sin_alcance(monkeypatch):
    # La sonda lleva solo 20 min midiendo: falta de datos, no divergencia.
    estado, _, regiones = _escenario(monkeypatch, (20, None))
    assert regiones["cloudflare"]["estado"] == "caido"


def test_vuelve_a_medir_ok_y_deja_de_estar_sin_alcance(monkeypatch):
    _escenario(monkeypatch, (70, None))
    with session_scope() as s:
        svc = s.scalar(select(Service).where(Service.slug == "esval"))
        medir(s, svc, "cloudflare", "ok", 200, minutos=0)
        s.flush()
        status.run(s)
        st = state_of(s, svc)
        assert st.regions["cloudflare"]["estado"] == "operativo"
        assert not any("no alcanza" in m for m in st.reasons)


def test_apagado_con_cero_minutos(monkeypatch):
    monkeypatch.setattr(get_settings(), "divergencia_minutos", 0)
    estado, _, regiones = _escenario(monkeypatch, (70, None))
    assert regiones["cloudflare"]["estado"] == "caido"


def test_una_sola_consulta_sql_de_historia_por_ejecucion(monkeypatch):
    _escenario(monkeypatch, (70, None))
    sentencias = []
    escuchar = lambda conn, cursor, statement, *a: sentencias.append(statement.lower())  # noqa: E731
    event.listen(get_engine(), "before_cursor_execute", escuchar)
    try:
        with session_scope() as s:
            status.run(s)
    finally:
        event.remove(get_engine(), "before_cursor_execute", escuchar)
    historia = [q for q in sentencias if "from checks" in q and "group by checks.service_id, checks.region" in q]
    assert len(historia) == 1, historia


# ------------------------------------------------------------------ histéresis y casos de borde
def _ciclo(s, svc, momento, kinds):
    """Un ciclo de medición en `momento`: kinds = {región: kind}."""
    for reg in s.query(Region):
        reg.last_seen_at = momento
    for reg, kind in kinds.items():
        s.add(Check(service_id=svc.id, region=reg, ts=momento, kind=kind, status_code=200 if kind == "ok" else None,
                    latency_ms=300 if kind == "ok" else None, detail="HTTP 200" if kind == "ok" else kind))


def _recuperadas(minutos_estables, otras_fallaron_hasta=70):
    """Las otras 2 redes cayeron junto con cloudflare y se recuperaron hace `minutos_estables` min."""
    def extra(s, svc):
        for reg in ("santiago", "santiago-hogar"):
            _fallar(s, svc, reg, otras_fallaron_hasta, desde_min=minutos_estables + 2)
    return extra


def test_caida_real_que_se_recupera_no_deja_a_cloudflare_sin_alcance_hasta_que_las_otras_estan_estables(monkeypatch):
    # las otras 2 redes se recuperaron hace 5 min (con fallas antes): todavía no hay estabilidad
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), extra=_recuperadas(5))
    assert regiones["cloudflare"]["estado"] != "sin_alcance" and not any("no alcanza" in m for m in motivos)


def test_pasada_la_estabilidad_si_queda_sin_alcance(monkeypatch):
    # recuperadas hace 20 min (> 15 estables): ahora sí
    monkeypatch.setattr(get_settings(), "divergencia_estable_minutos", 15)

    def extra(s, svc):
        _recuperadas(20)(s, svc)
        for reg in ("santiago", "santiago-hogar"):  # ok sostenido desde hace 20 min
            for m in range(3, 20, 2):
                medir(s, svc, reg, "ok", 200, minutos=m)
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), extra=extra)
    assert regiones["cloudflare"]["estado"] == "sin_alcance" and estado == "operativo"


def test_una_falla_suelta_de_una_red_buena_no_la_devuelve_al_consenso(monkeypatch):
    _escenario(monkeypatch, (70, None))
    t0 = utcnow()
    with session_scope() as s:
        svc = s.scalar(select(Service).where(Service.slug == "esval"))
        momento = t0 + timedelta(minutes=2)
        _ciclo(s, svc, momento, {"santiago": "timeout", "santiago-hogar": "ok", "cloudflare": "timeout"})
        status.run(s, momento + timedelta(seconds=10))
        st = state_of(s, svc)
        assert st.regions["cloudflare"]["estado"] == "sin_alcance" and st.state == "operativo"
        assert s.query(Incident).count() == 0


def test_fallas_sostenidas_de_una_red_buena_devuelven_el_consenso(monkeypatch):
    _escenario(monkeypatch, (70, None))
    t0 = utcnow()
    with session_scope() as s:
        svc = s.scalar(select(Service).where(Service.slug == "esval"))
        estados = []
        for m in range(1, 14):
            momento = t0 + timedelta(minutes=m)
            _ciclo(s, svc, momento, {"santiago": "timeout", "santiago-hogar": "ok", "cloudflare": "timeout"})
            status.run(s, momento + timedelta(seconds=10))
            estados.append(state_of(s, svc).regions["cloudflare"]["estado"])
        assert estados[1] == "sin_alcance"           # una falla suelta no basta
        assert estados[-1] != "sin_alcance"           # sin ok de santiago en 10 min, solo queda 1 red buena


def test_incidente_abierto_por_la_red_sin_alcance_se_cierra(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    t0 = utcnow()
    with session_scope() as s:
        svc = mk_service(s, "esval")
        regions(s, "santiago", "santiago-hogar", "cloudflare")
        seen_ok(s, svc)
        _fallar(s, svc, "cloudflare", 70)
        s.add(Incident(service_id=svc.id, started_at=t0 - timedelta(hours=1), peak_state="caido", summary="x", timeline=[]))
        s.flush()
        for m in range(0, 8):
            momento = t0 + timedelta(minutes=m, seconds=10)
            _ciclo(s, svc, momento, {"santiago": "ok", "santiago-hogar": "ok", "cloudflare": "timeout"})
            status.run(s, momento)
            ev = state_of(s, svc)
            assert ev.state == "operativo" and ev.regions["cloudflare"]["estado"] == "sin_alcance"
        incidentes = s.query(Incident).all()
        assert len(incidentes) == 1 and incidentes[0].ended_at is not None


def test_par_excluido_no_cuenta_como_otra_red(monkeypatch):
    monkeypatch.setattr(get_settings(), "probe_exclude", {"santiago-hogar": ["esval"]})
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), nombres=("santiago", "cloudflare"))
    assert regiones["cloudflare"]["estado"] == "caido"


def test_par_pausado_por_el_breaker_no_cuenta_como_otra_red(monkeypatch):
    def extra(s, svc):
        s.add(ProbeBreaker(service_id=svc.id, probe="santiago-hogar", state="OPEN", consecutive=3, opened_count=1,
                           failovers=0, last_evidence="ACCESS_RESTRICTED",
                           next_attempt_at=utcnow() + timedelta(minutes=5)))
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), hogar="bloqueado", extra=extra)
    assert regiones["santiago-hogar"]["estado"] == "restringido" and regiones["cloudflare"]["estado"] == "caido"


def test_la_red_restringida_no_se_declara_sin_alcance(monkeypatch):
    def extra(s, svc):
        s.query(Check).filter(Check.region == "cloudflare", Check.ts > utcnow() - timedelta(seconds=40)).delete()
        medir(s, svc, "cloudflare", "bloqueado", 403, minutos=0)
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), extra=extra)
    assert regiones["cloudflare"]["estado"] == "restringido"


REDES_B = {**REDES, "cloudflare-b": "cloudflare"}


def test_red_con_dos_sondas_donde_una_no_tiene_historia(monkeypatch):
    nombres = ("santiago", "santiago-hogar", "cloudflare", "cloudflare-b")
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), nombres=nombres, redes=REDES_B,
                                           extra=lambda s, svc: _fallar(s, svc, "cloudflare-b", 10))
    assert regiones["cloudflare"]["estado"] == "caido" and regiones["cloudflare-b"]["estado"] == "caido"
    assert not any("no alcanza" in m for m in motivos)


def test_red_con_dos_sondas_con_historia_completa_queda_sin_alcance(monkeypatch):
    nombres = ("santiago", "santiago-hogar", "cloudflare", "cloudflare-b")
    estado, motivos, regiones = _escenario(monkeypatch, (70, None), nombres=nombres, redes=REDES_B,
                                           extra=lambda s, svc: _fallar(s, svc, "cloudflare-b", 70))
    assert regiones["cloudflare"]["estado"] == regiones["cloudflare-b"]["estado"] == "sin_alcance"
    assert estado == "operativo" and sum("no alcanza" in m or "no alcanzan" in m for m in motivos) == 1


def test_ficha_y_metricas(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    with TestClient(app) as c:
        with session_scope() as s:
            svc = s.scalar(select(Service).where(Service.slug == "ebay"))
            regions(s, "santiago", "santiago-hogar", "cloudflare")
            seen_ok(s, svc)
            _fallar(s, svc, "cloudflare", 70)
            for reg in ("santiago", "santiago-hogar"):
                medir(s, svc, reg, "ok", 200)
            status.run(s)
        html = c.get("/s/ebay").text
        assert "No alcanza este sitio" in html
        assert "Falla desde" not in html and "Sin respuesta" not in html
        d = c.get("/api/metricas").json()
        assert d["redes_sin_alcance"] == {"pares_servicio_red": 1, "por_red": {"cloudflare": 1}}
