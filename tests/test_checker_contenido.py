"""Clasificación de la página final: 200 con reto, mantenimiento, contenido inesperado y página de paso."""
from datetime import timedelta

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pulso import checker, status
from pulso.db import session_scope, utcnow
from pulso.models import Check, Dependency, Incident, ProbeState, Region, Service, ServiceState


def _check(handler, url="http://sitio.example/", contenido=None, monkeypatch=None):
    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    return checker.check_url(url, contenido=contenido, transport=httpx.MockTransport(handler))


def _html(body: str):
    return {"content-type": "text/html; charset=utf-8"}


def test_200_con_reto_antibot_no_es_ok(monkeypatch):
    def handler(req):
        if req.method == "HEAD":
            return httpx.Response(200, headers=_html(""), content=b"")
        return httpx.Response(200, headers=_html(""), content=b"<html><title>Just a moment...</title></html>")

    res = _check(handler, monkeypatch=monkeypatch)
    assert res.kind == "bloqueado" and not res.failed and "anti-robots" in res.detail


def test_200_con_cf_mitigated_es_reto_aunque_sea_get(monkeypatch):
    def handler(req):
        if req.method == "HEAD":
            return httpx.Response(405, headers=_html(""), content=b"")
        return httpx.Response(200, headers={**_html(""), "cf-mitigated": "challenge"}, content=b"ok")

    res = _check(handler, monkeypatch=monkeypatch)
    assert res.kind == "bloqueado" and "cf-mitigated" in res.detail


def test_200_con_mantenimiento_configurado(monkeypatch):
    def handler(req):
        return httpx.Response(200, headers=_html(""), content=b"<h1>Mantenimiento programado</h1>")

    res = _check(handler, contenido={"mantenimiento": ["Mantenimiento programado"]}, monkeypatch=monkeypatch)
    assert res.kind == "mantenimiento" and not res.failed


def test_503_con_pagina_de_mantenimiento_no_es_caida(monkeypatch):
    def handler(req):
        return httpx.Response(503, headers=_html(""), content=b"<h1>Mantenimiento programado</h1>")

    res = _check(handler, contenido={"mantenimiento": ["Mantenimiento programado"]}, monkeypatch=monkeypatch)
    assert res.kind == "mantenimiento" and not res.failed


def test_200_sin_el_contenido_esperado_es_falla_funcional(monkeypatch):
    def handler(req):
        return httpx.Response(200, headers=_html(""), content=b"<title>Application Error</title>")

    res = _check(handler, contenido={"debe_contener": ["Banco Ejemplo"]}, monkeypatch=monkeypatch)
    assert res.kind == "contenido" and res.failed and "Banco Ejemplo" in res.detail


def test_destino_final_fuera_de_la_lista(monkeypatch):
    def handler(req):
        return httpx.Response(200, headers=_html(""), content=b"<h1>Banco Ejemplo</h1>")

    res = _check(handler, url="http://malo.example/", contenido={"debe_contener": ["Banco Ejemplo"],
                                                                  "hosts_finales": ["bueno.example"]},
                 monkeypatch=monkeypatch)
    assert res.kind == "contenido" and "malo.example" in res.detail


def test_meta_refresh_se_sigue_tambien_cuando_el_sitio_no_acepta_head(monkeypatch):
    def handler(req):
        if req.method == "HEAD":
            return httpx.Response(405, headers=_html(""), content=b"")
        if req.url.path == "/":
            return httpx.Response(200, headers=_html(""), content=(
                b'<html><meta http-equiv="refresh" content="0; url=/caido"></html>'))
        return httpx.Response(503, headers=_html(""), content=b"sin servicio")

    res = _check(handler, monkeypatch=monkeypatch)
    assert res.kind == "http_5xx" and res.hops == [200, 503]


def test_catalogo_valida_y_guarda_contenido():
    from pulso import catalog

    item = catalog.validate({"slug": "sitio", "nombre": "Sitio", "url": "https://sitio.example/",
                             "contenido": {"debe_contener": ["Inicio"], "mantenimiento": ["Mantenimiento"],
                                           "hosts_finales": ["sitio.example"], "min_bytes": 100}})
    assert item["contenido"]["debe_contener"] == ["Inicio"]
    assert item["contenido"]["min_bytes"] == 100


def test_monitor_publica_user_agent_y_contacto():
    from pulso.web.app import app

    with TestClient(app) as c:
        html = c.get("/monitor").text
    assert "isdownMonitor/1.0" in html and "/monitor" in html and "Verified Bots" in html


# ------------------------------------------------------------------ estado parcial e independencia
def _servicio(s, slug="sitio-parcial"):
    svc = Service(slug=slug, name=slug.title(), category="Pruebas", url=f"https://{slug}.example/")
    s.add(svc)
    s.flush()
    s.add(Check(service_id=svc.id, region="a", ts=utcnow() - timedelta(hours=2), kind="ok", status_code=200,
                latency_ms=200))
    return svc


def _medir(s, svc, region, kind, veces=3, now=None):
    now = now or utcnow()
    for i in range(veces):
        s.add(Check(service_id=svc.id, region=region, ts=now - timedelta(seconds=60 * i + 5), kind=kind,
                    status_code=200 if kind == "ok" else None, latency_ms=250 if kind == "ok" else None,
                    detail="HTTP 200" if kind == "ok" else kind))


def test_una_red_de_tres_falla_se_muestra_parcial_sin_incidente():
    with session_scope() as s:
        svc = _servicio(s)
        for r in ("a", "b", "c"):
            s.add(Region(name=r, last_seen_at=utcnow()))
        _medir(s, svc, "a", "timeout")
        _medir(s, svc, "b", "ok")
        _medir(s, svc, "c", "ok")
        status.run(s)
        st = s.get(ServiceState, svc.id)
        assert st.state == "problemas"
        assert st.regions["a"]["estado"] == "caido"
        assert s.scalar(select(func.count()).select_from(Incident)) == 0


def test_worker_de_cloudflare_no_confirma_caida_de_sitio_cloudflare():
    with session_scope() as s:
        svc = _servicio(s, "sitio-cf")
        s.add(Dependency(service_id=svc.id, kind="cdn", provider_key="cloudflare"))
        for r in ("cloudflare", "santiago", "hogar"):
            s.add(Region(name=r, last_seen_at=utcnow()))
        _medir(s, svc, "cloudflare", "timeout")
        _medir(s, svc, "santiago", "ok")
        _medir(s, svc, "hogar", "ok")
        status.run(s)
        st = s.get(ServiceState, svc.id)
        assert st.state == "operativo"
        assert st.regions["cloudflare"]["independiente"] is False
        assert s.scalar(select(func.count()).select_from(Incident)) == 0


def test_contenido_inesperado_desde_una_red_es_parcial():
    with session_scope() as s:
        svc = _servicio(s, "sitio-contenido")
        for r in ("a", "b", "c"):
            s.add(Region(name=r, last_seen_at=utcnow()))
        _medir(s, svc, "a", "contenido")
        _medir(s, svc, "b", "ok")
        _medir(s, svc, "c", "ok")
        status.run(s)
        st = s.get(ServiceState, svc.id)
        assert st.state == "problemas" and st.regions["a"]["estado"] == "caido"
        assert s.scalar(select(func.count()).select_from(Incident)) == 0


def test_sitio_que_ya_responde_no_se_muestra_caido_por_esperar_la_segunda_red():
    with session_scope() as s:
        svc = _servicio(s, "sitio-recuperado")
        for r in ("centro", "residencial"):
            s.add(Region(name=r, last_seen_at=utcnow()))
        _medir(s, svc, "centro", "timeout")
        _medir(s, svc, "residencial", "timeout")
        status.run(s)
        assert s.get(ServiceState, svc.id).state == "caido"
        # La red residencial deja de reportar; el centro vuelve a responder.
        s.query(Check).filter(Check.service_id == svc.id, Check.region == "residencial").delete()
        s.query(Region).filter(Region.name == "residencial").delete()
        t0 = utcnow()
        for i in range(3):
            s.add(Check(service_id=svc.id, region="centro", ts=t0 - timedelta(seconds=60 * i + 5), kind="ok",
                        status_code=200, latency_ms=200, detail="HTTP 200"))
        status.run(s, t0)
        st = s.get(ServiceState, svc.id)
        assert st.state == "operativo"  # la ficha refleja lo que ya se mide
        assert any("Recuperación en observación" in r for r in st.reasons)
        assert s.scalar(select(func.count()).select_from(Incident).where(Incident.ended_at.is_(None))) == 1


def test_autodiagnostico_fallido_no_vota():
    with session_scope() as s:
        svc = _servicio(s, "sitio-sonda-rota")
        for r in ("vps", "casa"):
            s.add(Region(name=r, last_seen_at=utcnow()))
        s.add(ProbeState(name="casa", last_heartbeat_at=utcnow(),
                         heartbeat={"estado": "ok", "autodiagnostico": {"ok": False, "problemas": ["DNS"]}}))
        _medir(s, svc, "vps", "ok")
        _medir(s, svc, "casa", "timeout")
        resultado = status.run(s)
        assert "casa" not in resultado["regiones"] and resultado["autodiagnostico"]["casa"]["ok"] is False
        assert s.get(ServiceState, svc.id).state == "operativo"
