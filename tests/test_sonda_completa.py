"""Alcance «todos» (["*"]) de la sonda de Cloudflare: 407 servicios en 10 fragmentos de 41."""
import secrets
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from pulso import failover, sondas
from pulso.config import get_settings
from pulso.db import session_scope
from pulso.web.app import app
from pulso.models import Service

SECRETO = "secreto-de-prueba-cloudflare-0123456789"
TOTAL, LOTE = 407, 41


def firmar(ruta, probe="cloudflare"):
    ts, nonce = str(int(time.time())), secrets.token_urlsafe(18)
    return {"X-Isdown-Probe": probe, "X-Isdown-Ts": ts, "X-Isdown-Nonce": nonce,
            "X-Isdown-Signature": sondas.firma(SECRETO, "GET", ruta, ts, nonce, b"")}


@pytest.fixture
def todos(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "probe_secrets", {"cloudflare": SECRETO, "santiago-hogar": SECRETO})
    monkeypatch.setattr(cfg, "probe_scopes", {"cloudflare": ["*"]})
    monkeypatch.setattr(cfg, "probe_batch", {"cloudflare": LOTE})
    monkeypatch.setattr(cfg, "probe_exclude", {})
    monkeypatch.setattr(cfg, "probe_fallback", {})
    monkeypatch.setattr(cfg, "probe_modes", {})
    with TestClient(app) as c:
        with session_scope() as s:
            s.execute(update(Service).values(active=False))  # catálogo de prueba propio
            s.add_all(Service(slug=f"svc-{i:03d}", name=f"S{i}", category="Pruebas", url=f"https://s{i}.example.cl/",
                              active=True) for i in range(TOTAL))
            s.add(Service(slug="inactivo", name="X", category="Pruebas", url="https://x.example.cl/", active=False))
        yield c


def fragmentos(s, probe="cloudflare"):
    return [sondas.lote(s, probe, n) for n in range(12)]


def test_407_servicios_en_10_fragmentos_de_41(todos):
    with session_scope() as s:
        frs = fragmentos(s)
        assert [len(f) for f in frs] == [41] * 9 + [38] + [0, 0]
        ids = [svc.id for f in frs for svc in f]
        assert len(ids) == len(set(ids)) == TOTAL                      # todos, sin repetidos
        assert ids == sorted(ids)                                      # orden estable por id
        assert "inactivo" not in {svc.slug for f in frs for svc in f}
        assert sondas.lote(s, "cloudflare", -1) == []
        # un servicio nuevo entra solo, al final
        s.add(Service(slug="svc-nuevo", name="N", category="Pruebas", url="https://n.example.cl/", active=True))
        s.flush()
        assert [svc.slug for svc in sondas.lote(s, "cloudflare", 9)][-1] == "svc-nuevo"
        assert sondas.alcance_ids(s)["cloudflare"] == {svc.id for f in fragmentos(s) for svc in f}
        assert sondas.slugs_inexistentes(s, "cloudflare") == []


def test_exclude_y_veto_con_alcance_todos(todos, monkeypatch):
    monkeypatch.setattr(get_settings(), "probe_exclude", {"cloudflare": ["svc-000", "svc-100"]})
    with session_scope() as s:
        brutos = fragmentos(s)
        medibles = [svc for f in brutos for svc in failover.objetivos(s, "cloudflare", f)]
        assert len(medibles) == TOTAL - 2 and not {"svc-000", "svc-100"} & {m.slug for m in medibles}
        permitidos = sondas.alcance_ids(s, con_respaldo=True)["cloudflare"]
        assert len(permitidos) == TOTAL - 2
        assert not sondas.mide("cloudflare", "svc-000") and sondas.mide("cloudflare", "svc-001")
        # como segunda opinión (FALLBACK) la sonda sí puede enviar el resultado de un vetado
        monkeypatch.setattr(get_settings(), "probe_fallback", {"cloudflare": ["svc-000"]})
        assert len(sondas.alcance_ids(s, con_respaldo=True)["cloudflare"]) == TOTAL - 1


def test_exclude_sin_alcance_declarado_no_cambia(todos, monkeypatch):
    monkeypatch.setattr(get_settings(), "probe_exclude", {"santiago-hogar": ["svc-000"]})
    with session_scope() as s:
        assert len(sondas.alcance_ids(s)["santiago-hogar"]) == TOTAL - 1
        assert len(sondas.lote(s, "santiago-hogar", 0)) == TOTAL and sondas.lote(s, "santiago-hogar", 1) == []


def test_listas_explicitas_siguen_igual(todos, monkeypatch):
    monkeypatch.setattr(get_settings(), "probe_scopes", {"cloudflare": ["svc-005", "svc-001", "nada"]})
    monkeypatch.setattr(get_settings(), "probe_batch", {"cloudflare": 1})
    with session_scope() as s:
        assert [svc.slug for svc in sondas.lote(s, "cloudflare", 0)] == ["svc-005"]
        assert [svc.slug for svc in sondas.lote(s, "cloudflare", 1)] == ["svc-001"]
        assert sondas.lote(s, "cloudflare", 2) == []
        assert sondas.slugs_inexistentes(s, "cloudflare") == ["nada"]
        assert not sondas.alcance_todos("cloudflare") and not sondas.mide("cloudflare", "svc-002")


def test_tamano_de_lote_y_valores_por_omision(todos, monkeypatch):
    assert sondas.LOTE_MAXIMO == 50 and sondas.tamano_lote("cloudflare") == 41
    monkeypatch.setattr(get_settings(), "probe_batch", {"cloudflare": 500})
    assert sondas.tamano_lote("cloudflare") == 50
    assert sondas.tamano_lote("otra") == sondas.LOTE_POR_OMISION == 8


def test_objetivos_devuelve_limite_y_concurrencia_por_sonda(todos, monkeypatch):
    ruta = "/api/interno/v2/objetivos?fragmento=9"
    d = todos.get(ruta, headers=firmar(ruta)).json()
    assert len(d["lote"]) == 38 and d["limite_subsolicitudes"] == 41 * 4 + sondas.MARGEN_SUBSOLICITUDES
    assert d["concurrencia"] == 6 and d["plazo_ms"] == sondas.PLAZO_ANCHO_MS
    # sonda con lote pequeño: igual que antes (40 y 4)
    monkeypatch.setattr(get_settings(), "probe_batch", {"cloudflare": 10})
    ruta = "/api/interno/v2/objetivos?fragmento=0"
    d = todos.get(ruta, headers=firmar(ruta)).json()
    assert (len(d["lote"]), d["limite_subsolicitudes"], d["concurrencia"], d["plazo_ms"]) == (10, 40, 4, 25_000)
    # sonda sin alcance declarado (VPS / PC): todo el catálogo en el fragmento 0, límites de siempre
    ruta = "/api/interno/v2/objetivos"
    d = todos.get(ruta, headers=firmar(ruta, "santiago-hogar")).json()
    assert len(d["lote"]) == TOTAL and d["limite_subsolicitudes"] == 40 and d["concurrencia"] == 4


def test_resumen_alcance_cuenta_el_catalogo_y_avisa_si_no_alcanzan_los_workers(todos):
    with session_scope() as s:
        info = sondas.resumen_alcance(s, "cloudflare")
        assert info["servicios"] == TOTAL and info["fragmentos"] == 10 and "aviso" not in info
        s.add_all(Service(slug=f"extra-{i}", name="E", category="Pruebas", url=f"https://e{i}.example.cl/",
                          active=True) for i in range(5))
        s.flush()
        info = sondas.resumen_alcance(s, "cloudflare")
        assert info["fragmentos"] == 11 and "2 servicios quedarían sin medir" in info["aviso"]
