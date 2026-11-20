"""Salud de Pulso, avisos por Telegram, simulacro, términos y base de geolocalización."""
import os
import time
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from pulso import avisos, geoip, salud, status
from pulso.config import get_settings
from pulso.db import session_scope, utcnow
from pulso.models import Check, Incident, Region, SchedulerRun, Service, ServiceState
from pulso.web.app import app


# ------------------------------------------------------------------ salud
def test_sin_sondas_no_esta_sano_y_avisa_en_el_sitio():
    with session_scope() as s:
        r = salud.revisar(s)
    assert not r["ok"] and "ninguna sonda reporta" in r["problemas"][0]
    with TestClient(app) as c:
        assert c.get("/api/salud").status_code == 503
        assert "Datos desactualizados" in c.get("/").text


def test_con_sondas_y_motor_esta_sano():
    with session_scope() as s:
        s.add(Region(name="santiago", last_seen_at=utcnow()))
        s.add(SchedulerRun(name="estado", last_run_at=utcnow(), last_result={}))
    with TestClient(app) as c:
        r = c.get("/api/salud")
        assert r.status_code == 200 and r.json()["sondas_activas"] == ["santiago"]
        assert "Datos desactualizados" not in c.get("/").text


def test_motor_detenido_no_esta_sano():
    with session_scope() as s:
        s.add(Region(name="santiago", last_seen_at=utcnow()))
        s.add(SchedulerRun(name="estado", last_run_at=utcnow() - timedelta(minutes=10), last_result={}))
        r = salud.revisar(s)
    assert not r["ok"] and "detenido" in r["problemas"][0]


# ------------------------------------------------------------------ avisos
def _svc(s, slug="banco"):
    svc = Service(slug=slug, name="Banco", category="Bancos", url="https://banco.example/")
    s.add(svc)
    s.flush()
    s.add(Check(service_id=svc.id, region="santiago", ts=utcnow() - timedelta(hours=2), kind="ok",
                status_code=200, latency_ms=100))
    return svc


def test_incidente_genera_eventos_para_avisar():
    with session_scope() as s:
        s.add(Region(name="santiago", last_seen_at=utcnow()))
        s.add(Region(name="saopaulo", last_seen_at=utcnow()))
        svc = _svc(s)
        for reg in ("santiago", "saopaulo"):
            for i in range(3):
                s.add(Check(service_id=svc.id, region=reg, ts=utcnow() - timedelta(seconds=60 * i + 5),
                            kind="http_5xx", status_code=503))
        res = status.run(s)
    ev = res["eventos"]
    assert ev and ev[0]["tipo"] == "abierto" and ev[0]["estado"] == "caido"
    texto = avisos.formatear(ev, "https://pulso.example")
    assert "Banco: Caído" in texto and "https://pulso.example/s/banco" in texto


def test_sin_datos_no_cierra_el_incidente():
    with session_scope() as s:
        svc = _svc(s)
        s.add(Incident(service_id=svc.id, started_at=utcnow() - timedelta(minutes=30), peak_state="caido"))
        s.add(ServiceState(service_id=svc.id, state="caido", healthy_since=None))
        status.run(s, utcnow() + timedelta(minutes=10))  # sin sondas: queda "Sin datos"
        assert s.query(Incident).one().ended_at is None


def test_avisos_sin_configuracion_no_envian(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no debía enviar")))
    assert avisos.avisar_eventos([{"tipo": "cerrado", "servicio": "X", "slug": "x", "estado": "operativo"}]) is False


def test_avisos_con_configuracion_envian(monkeypatch):
    enviados = []
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "123:abc")
    monkeypatch.setattr(get_settings(), "telegram_chat_id", "42")
    monkeypatch.setattr(httpx, "post", lambda url, json, **k: (enviados.append((url, json)),
                                                                httpx.Response(200, request=httpx.Request("POST", url)))[1])
    assert avisos.enviar("hola") is True
    assert enviados[0][0].endswith("/bot123:abc/sendMessage") and enviados[0][1]["chat_id"] == "42"


# ------------------------------------------------------------------ simulacro
def test_sonda_solo_revisa_host_interno_si_esta_autorizado(monkeypatch):
    from pulso import checker

    class Ok:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def request(self, method, url, **kw): return httpx.Response(200)

    monkeypatch.setattr(checker.httpx, "Client", Ok)
    monkeypatch.setattr(checker, "resolve_any", lambda host: ["172.18.0.5"])
    sin = checker.check_url("http://objetivo:8080/")
    assert sin.kind == "otro" and "puerto" in sin.detail
    con = checker.check_url("http://objetivo:8080/", simulacro_host="objetivo")
    assert con.kind == "ok"
    otro = checker.check_url("http://otro-interno:8080/", simulacro_host="objetivo")
    assert otro.kind == "otro"


def test_sitio_de_prueba_cambia_de_modo_con_token():
    from pulso.objetivo import app as objetivo

    with TestClient(objetivo) as c:
        assert c.get("/").status_code == 200
        assert c.post("/_modo/error").status_code == 401
        h = {"X-Pulso-Token": get_settings().checker_token}
        assert c.post("/_modo/error", headers=h).status_code == 200
        assert c.get("/").status_code == 503
        assert c.post("/_modo/inventado", headers=h).status_code == 422
        c.post("/_modo/ok", headers=h)


# ------------------------------------------------------------------ términos y geoip
def test_terminos(monkeypatch):
    monkeypatch.setattr(get_settings(), "contact_email", "hola@pulso.example")
    with TestClient(app) as c:
        html = c.get("/terminos").text
        assert "No guardamos tu dirección IP" in html and "hola@pulso.example" in html
        assert "/terminos" in c.get("/sitemap.xml").text
        assert 'href="/terminos"' in c.get("/").text


def test_geoip_necesita_actualizar(tmp_path):
    p = tmp_path / "x.mmdb"
    assert geoip.necesita_actualizar(p)
    p.write_bytes(b"x")
    assert not geoip.necesita_actualizar(p)
    viejo = time.time() - 40 * 86400
    os.utime(p, (viejo, viejo))
    assert geoip.necesita_actualizar(p)
