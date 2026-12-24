"""Fase 1 de confiabilidad: sonda v2 (Cloudflare), consenso por redes, sondas sospechosas, salud,
programador y Telegram. Escenarios A–H de docs/fase1-confiabilidad.md."""
import json
import secrets
import time
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pulso import avisos, salud, scheduler, sondas, status
from pulso.config import get_settings
from pulso.db import aware, session_scope, utcnow
from pulso.models import (Check, Incident, OfficialStatus, ProbeBatch, ProbeState, Region, SchedulerRun, Service,
                          ServiceState, TelegramDelivery)
from pulso.web.app import app

SECRETO = "secreto-de-prueba-cloudflare-0123456789"


@pytest.fixture
def cf(monkeypatch):
    """Configura la sonda cloudflare con alcance sobre dos servicios reales del catálogo."""
    cfg = get_settings()
    monkeypatch.setattr(cfg, "probe_secrets", {"cloudflare": SECRETO})
    monkeypatch.setattr(cfg, "probe_scopes", {"cloudflare": ["khipu", "bancoestado"]})
    monkeypatch.setattr(cfg, "probe_modes", {})
    monkeypatch.setattr(cfg, "alert_probe_networks",
                        {"santiago": "vultr", "santiago-hogar": "hogar", "cloudflare": "cloudflare"})
    with TestClient(app) as c:
        yield c


def firmar(metodo, ruta, cuerpo=b"", ts=None, nonce=None, secreto=SECRETO, probe="cloudflare"):
    ts = str(int(ts if ts is not None else time.time()))
    nonce = nonce or secrets.token_urlsafe(18)
    return {"X-Isdown-Probe": probe, "X-Isdown-Ts": ts, "X-Isdown-Nonce": nonce,
            "X-Isdown-Signature": sondas.firma(secreto, metodo, ruta, ts, nonce, cuerpo)}


def ids(*slugs):
    with session_scope() as s:
        return [s.scalar(select(Service.id).where(Service.slug == slug)) for slug in slugs]


def lote(resultados, lote_id=None, medido=None):
    medido = medido or utcnow()
    return json.dumps({"lote_id": lote_id or secrets.token_urlsafe(12), "medido_en": medido.isoformat(),
                       "resultados": resultados}).encode()


def resultado(sid, kind="ok", medido=None, **extra):
    return {"service_id": sid, "kind": kind, "status_code": 200 if kind == "ok" else None, "latency_ms": 300,
            "detail": "HTTP 200", "medido_en": (medido or utcnow()).isoformat(), **extra}


def post(c, ruta, cuerpo, **kw):
    return c.post(ruta, content=cuerpo, headers={**firmar("POST", ruta, cuerpo, **kw), "Content-Type": "application/json"})


# ------------------------------------------------------------------ autenticación y contrato
def test_objetivos_solo_entrega_el_alcance_con_hosts(cf):
    r = cf.get("/api/interno/v2/objetivos?fragmento=0", headers=firmar("GET", "/api/interno/v2/objetivos?fragmento=0"))
    assert r.status_code == 200
    data = r.json()
    assert [x["slug"] for x in data["lote"]] == ["khipu", "bancoestado"]
    assert "www.bancoestado.cl" in data["lote"][1]["hosts"] and data["limite_subsolicitudes"] == 40
    vacio = cf.get("/api/interno/v2/objetivos?fragmento=5", headers=firmar("GET", "/api/interno/v2/objetivos?fragmento=5"))
    assert vacio.json()["lote"] == []


@pytest.mark.parametrize("cambio", ["firma", "secreto", "sonda", "hora", "nonce_corto"])
def test_autenticacion_rechaza_manipulaciones(cf, cambio):
    ruta = "/api/interno/v2/objetivos"
    h = firmar("GET", ruta)
    if cambio == "firma":
        h["X-Isdown-Signature"] = "0" * 64
    elif cambio == "secreto":
        h = firmar("GET", ruta, secreto="otro-secreto")
    elif cambio == "sonda":
        h = firmar("GET", ruta, probe="inventada")
    elif cambio == "hora":
        h = firmar("GET", ruta, ts=time.time() - 3600)
    elif cambio == "nonce_corto":
        h = firmar("GET", ruta, nonce="abc")
    assert cf.get(ruta, headers=h).status_code == 401


def test_cuerpo_manipulado_y_ruta_firmada(cf):
    cuerpo = lote([resultado(ids("khipu")[0])])
    h = firmar("POST", "/api/interno/v2/resultados", cuerpo)
    otro = lote([resultado(ids("khipu")[0], kind="timeout")])
    assert cf.post("/api/interno/v2/resultados", content=otro, headers=h).status_code == 401
    # Firmar para una ruta y usarla en otra (p. ej. el fragmento) también se rechaza.
    h = firmar("GET", "/api/interno/v2/objetivos?fragmento=0")
    assert cf.get("/api/interno/v2/objetivos?fragmento=1", headers=h).status_code == 401


def test_nonce_repetido_es_replay(cf):
    h = firmar("GET", "/api/interno/v2/objetivos")
    assert cf.get("/api/interno/v2/objetivos", headers=h).status_code == 200
    assert cf.get("/api/interno/v2/objetivos", headers=h).status_code == 401


def test_sonda_desactivada_y_lista_blanca_antigua(cf, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "probe_modes", {"cloudflare": "desactivada"})
    assert cf.get("/api/interno/v2/objetivos", headers=firmar("GET", "/api/interno/v2/objetivos")).status_code == 403
    import hmac
    legacy = lambda region: {"X-Pulso-Region": region,  # noqa: E731
                             "X-Pulso-Firma": hmac.new(cfg.checker_token.encode(), region.encode(), "sha256").hexdigest()}
    monkeypatch.setattr(cfg, "probe_legacy_regions", ["santiago"])
    assert cf.get("/api/interno/objetivos", headers=legacy("santiago")).status_code == 200
    assert cf.get("/api/interno/objetivos", headers=legacy("inventada")).status_code == 403
    # Una sonda v2 no puede entrar por el protocolo antiguo (sin nonce ni hora).
    monkeypatch.setattr(cfg, "probe_legacy_regions", [])
    assert cf.get("/api/interno/objetivos", headers=legacy("cloudflare")).status_code == 403


def test_resultados_idempotentes_y_hora_de_medicion(cf):
    khipu, banco = ids("khipu", "bancoestado")
    medido = utcnow() - timedelta(seconds=40)
    cuerpo = lote([resultado(khipu, medido=medido), resultado(banco, kind="timeout", medido=medido)], lote_id="lote-unico-1")
    r = post(cf, "/api/interno/v2/resultados", cuerpo)
    assert r.json() == {"guardados": 2, "rechazados": 0, "duplicado": False, "motivos": {}}
    again = post(cf, "/api/interno/v2/resultados", cuerpo)  # mismo lote, nonce nuevo
    assert again.json()["duplicado"] is True
    with session_scope() as s:
        filas = list(s.scalars(select(Check).where(Check.region == "cloudflare")))
        assert len(filas) == 2 and all(abs((aware(c.ts) - medido).total_seconds()) < 1 for c in filas)
        assert next(c for c in filas if c.kind == "timeout").latency_ms is None
        assert s.get(Region, "cloudflare").last_seen_at is not None


def test_resultados_rechaza_viejos_futuros_fuera_de_alcance_y_repetidos(cf):
    khipu, banco = ids("khipu", "bancoestado")
    otro = ids("github")[0]
    ahora = utcnow()
    cuerpo = lote([resultado(khipu, medido=ahora - timedelta(minutes=20)),   # escenario E
                   resultado(banco, medido=ahora + timedelta(minutes=5)),     # del futuro
                   resultado(otro),                                           # fuera de alcance
                   resultado(banco), resultado(banco),                        # repetido en el lote
                   resultado(khipu, kind="inventado")])
    r = post(cf, "/api/interno/v2/resultados", cuerpo).json()
    assert r["guardados"] == 1 and r["rechazados"] == 5
    assert r["motivos"] == {"antiguo": 1, "futuro": 1, "fuera_de_alcance": 1, "repetido": 1, "tipo_invalido": 1}
    with session_scope() as s:
        assert s.get(ProbeState, "cloudflare").rejected == 5


def test_sin_mediciones_validas_la_sonda_no_queda_activa(cf):
    khipu = ids("khipu")[0]
    post(cf, "/api/interno/v2/resultados", lote([resultado(khipu, medido=utcnow() - timedelta(minutes=30))]))
    assert post(cf, "/api/interno/v2/latido", json.dumps(
        {"ejecucion": "ejecucion-0001", "estado": "error", "error": "objetivos: HTTP 500"}).encode()).status_code == 200
    with session_scope() as s:
        assert s.get(Region, "cloudflare") is None  # el latido no la hace votar
        st = s.get(ProbeState, "cloudflare")
        assert st.heartbeat["estado"] == "error" and st.last_heartbeat_at


def test_limites_de_tamano(cf):
    khipu = ids("khipu")[0]
    grande = lote([resultado(khipu)] * 101)
    assert post(cf, "/api/interno/v2/resultados", grande).status_code in (413, 422)
    enorme = b"{" + b" " * (70 * 1024) + b"}"
    assert post(cf, "/api/interno/v2/resultados", enorme).status_code == 413
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(ProbeBatch)) == 0


def test_hosts_permitidos():
    assert sondas.hosts_permitidos("https://www.bancoestado.cl/") == ["bancoestado.cl", "www.bancoestado.cl"]
    assert sondas.hosts_permitidos("https://khipu.com/") == ["khipu.com", "www.khipu.com"]


# ------------------------------------------------------------------ consenso (escenarios)
def preparar(s, slug="servicio-fase1"):
    svc = Service(slug=slug, name="Servicio Fase 1", category="Pagos", url="https://ejemplo.cl/")
    s.add(svc)
    s.flush()
    s.add(Check(service_id=svc.id, region="santiago", ts=utcnow() - timedelta(hours=2), kind="ok"))
    return svc


def medir(s, svc, region, kinds, now=None, edad=5):
    now = now or utcnow()
    reg = s.get(Region, region) or Region(name=region)
    reg.last_seen_at = now
    s.add(reg)
    for i, k in enumerate(kinds):
        s.add(Check(service_id=svc.id, region=region, ts=now - timedelta(seconds=60 * i + edad), kind=k,
                    latency_ms=300 if k == "ok" else None))


@pytest.fixture
def redes(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks",
                        {"santiago": "vultr", "santiago-hogar": "hogar", "cloudflare": "cloudflare"})


def estado(s, svc):
    status.run(s)
    return s.get(ServiceState, svc.id)


def test_escenario_a_solo_vps_falla(redes):
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["timeout"] * 3)
        medir(s, svc, "cloudflare", ["ok"] * 3)
        medir(s, svc, "santiago-hogar", ["ok"] * 3)
        # La falla de una red se muestra como parcial desde ya, pero no se confirma como caída global.
        st = estado(s, svc)
        assert st.state == "problemas"
        assert any("El sitio responde desde otra red" in r for r in st.reasons)


def test_escenario_b_dos_de_tres_redes(redes):
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["timeout"] * 3)
        medir(s, svc, "cloudflare", ["timeout"] * 3)
        medir(s, svc, "santiago-hogar", ["ok"] * 3)
        assert estado(s, svc).state == "caido"


def test_escenario_c_pc_apagado(redes):
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["http_5xx"] * 3)
        medir(s, svc, "cloudflare", ["timeout"] * 3)
        st = estado(s, svc)
        assert st.state == "caido" and "2 de 2" in " ".join(st.reasons)


def test_escenario_d_bloqueo_no_es_caida(redes):
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["timeout"] * 3)
        medir(s, svc, "cloudflare", ["bloqueado"] * 3)
        assert estado(s, svc).state != "caido"


def test_escenario_e_medicion_vieja(redes):
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["timeout"] * 3)
        medir(s, svc, "cloudflare", ["timeout"] * 3, edad=20 * 60)  # última medición: hace 20 min
        assert estado(s, svc).state != "caido"


def test_escenario_f_una_sola_sonda(redes):
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["timeout"] * 3)
        assert estado(s, svc).state == "problemas"


def test_escenario_g_cobertura_parcial(redes, monkeypatch):
    with session_scope() as s:
        medido = preparar(s, "medido-por-cf")
        no_medido = preparar(s, "no-medido-por-cf")
    monkeypatch.setattr(get_settings(), "probe_scopes", {"cloudflare": ["medido-por-cf"]})
    with session_scope() as s:
        medido, no_medido = s.get(Service, medido.id), s.get(Service, no_medido.id)
        for svc in (medido, no_medido):
            medir(s, svc, "santiago", ["ok"] * 3)
        medir(s, medido, "cloudflare", ["ok"] * 3)
        status.run(s)
        assert "cloudflare" in s.get(ServiceState, medido.id).regions
        assert "cloudflare" not in s.get(ServiceState, no_medido.id).regions
    with session_scope() as s:
        det = salud.detalle(s)
        cf_info = next(x for x in det["sondas"] if x["sonda"] == "cloudflare")
        assert cf_info["servicios"] == 1


def test_escenario_h_oficial_sin_sondas(redes):
    with session_scope() as s:
        svc = preparar(s)
        s.add(OfficialStatus(service_id=svc.id, indicator="critical", description="Pagos caídos", fetched_at=utcnow()))
        st = estado(s, svc)
        assert st.state == "caido" and "página de estado oficial" in " ".join(st.reasons)


def test_sondas_misma_red_no_inflan(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", {"vultr-a": "vultr", "vultr-b": "vultr"})
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "vultr-a", ["timeout"] * 3)
        medir(s, svc, "vultr-b", ["timeout"] * 3)
        medir(s, svc, "hogar", ["ok"] * 3)
        assert estado(s, svc).state != "caido"  # una sola red falla


def test_sonda_en_observacion_no_vota(redes, monkeypatch):
    monkeypatch.setattr(get_settings(), "probe_modes", {"cloudflare": "observacion"})
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["timeout"] * 3)
        medir(s, svc, "cloudflare", ["timeout"] * 3)
        st = estado(s, svc)
        assert st.state == "problemas" and "cloudflare" not in st.regions
        assert status.run(s)["observacion"] == ["cloudflare"]


def test_modo_mal_escrito_no_vota(monkeypatch):
    monkeypatch.setattr(get_settings(), "probe_modes", {"cloudflare": "consensoo"})
    assert sondas.modo("cloudflare") == "observacion" and not sondas.vota("cloudflare")


def test_sonda_sospechosa_excluida(redes):
    with session_scope() as s:
        servicios = [preparar(s, f"masivo-{i}") for i in range(20)]
        for svc in servicios:
            medir(s, svc, "cloudflare", ["timeout"] * 3)   # Cloudflare ve todo caído…
            medir(s, svc, "santiago", ["ok"] * 3)           # …las otras dos redes, todo bien
            medir(s, svc, "santiago-hogar", ["ok"] * 3)
        res = status.run(s)
        assert list(res["sospechosas"]) == ["cloudflare"] and "cloudflare" not in res["regiones"]
        assert all(s.get(ServiceState, svc.id).state == "operativo" for svc in servicios)


def test_falla_masiva_real_no_marca_sospechosa(redes):
    with session_scope() as s:
        servicios = [preparar(s, f"real-{i}") for i in range(20)]
        for svc in servicios:
            for region in ("cloudflare", "santiago"):
                medir(s, svc, region, ["timeout"] * 3)
            medir(s, svc, "santiago-hogar", ["ok"] * 3)
        assert status.run(s)["sospechosas"] == {}


def test_sin_comparacion_no_se_marca(redes):
    with session_scope() as s:
        servicios = [preparar(s, f"solo-{i}") for i in range(20)]
        for svc in servicios:
            medir(s, svc, "cloudflare", ["timeout"] * 3)
        assert status.run(s)["sospechosas"] == {}


# ------------------------------------------------------------------ salud y programador
def test_salud_detalle_exige_dos_redes(redes):
    with session_scope() as s:
        svc = preparar(s)
        medir(s, svc, "santiago", ["ok"] * 3)
    scheduler._mark("estado", scheduler.task_status())
    with TestClient(app) as c:
        det = c.get("/api/salud/detalle").json()
        assert det["listo"] is False and any("2 redes" in p for p in det["problemas"])
        assert c.get("/api/salud").status_code == 200  # la prueba mínima no cambia
    with session_scope() as s:
        medir(s, s.get(Service, svc.id), "santiago-hogar", ["ok"] * 3)
    scheduler._mark("estado", scheduler.task_status())
    with TestClient(app) as c:
        det = c.get("/api/salud/detalle").json()
        assert det["motor"]["redes_votando"] == ["hogar", "vultr"] and det["listo"] is True, det["problemas"]
        assert "secreto" not in json.dumps(det).lower()


def test_salud_con_base_caida_responde_503(monkeypatch):
    def caer(*a, **k):
        raise RuntimeError("sin conexión")

    monkeypatch.setattr(salud, "revisar", caer)
    monkeypatch.setattr(salud, "detalle", caer)
    with TestClient(app) as c:
        r = c.get("/api/salud")
        assert r.status_code == 503 and r.json()["ok"] is False
        assert c.get("/api/salud/detalle").json()["base_de_datos"] is False


def test_error_de_tarea_queda_visible_hasta_el_proximo_exito():
    scheduler._mark_error("oficiales", ValueError("fuente rota"), 1200)
    with session_scope() as s:
        assert "oficiales" in salud.detalle(s)["tareas_con_error"]
    scheduler._mark("oficiales", {"leidas": 1})
    with session_scope() as s:
        assert "oficiales" not in salud.detalle(s)["tareas_con_error"]


def test_vigia_avisa_sondas_sospechosas_una_vez(monkeypatch):
    enviados = []
    monkeypatch.setattr(avisos, "enviar", lambda texto: enviados.append(texto) or True)
    scheduler._mark("estado", {"sospechosas": {"cloudflare": "ve fallar el 90 %"}})
    scheduler._mark("vigia", scheduler.task_vigia())
    scheduler._mark("vigia", scheduler.task_vigia())
    assert sum("cloudflare quedó sospechosa" in t for t in enviados) == 1
    scheduler._mark("estado", {"sospechosas": {}})
    scheduler._mark("vigia", scheduler.task_vigia())
    assert any("cloudflare volvió" in t for t in enviados)


def test_respaldo_externo_viejo(tmp_path, monkeypatch):
    marca = tmp_path / "ultima"
    monkeypatch.setattr(get_settings(), "backup_marker_path", str(marca))
    assert salud.respaldo_externo()["viejo"] is True  # sin marca todavía
    marca.write_text((utcnow() - timedelta(hours=3)).isoformat())
    assert salud.respaldo_externo() == {"edad_horas": 3.0, "viejo": False}
    marca.write_text((utcnow() - timedelta(hours=80)).isoformat())
    assert salud.respaldo_externo()["viejo"] is True


def test_retencion_limpia_nonces_y_lotes():
    from pulso.models import ProbeNonce

    viejo = utcnow() - timedelta(days=3)
    with session_scope() as s:
        s.add(ProbeNonce(probe="cloudflare", nonce="n" * 20, ts=viejo))
        s.add(ProbeBatch(probe="cloudflare", batch_id="lote-viejo-1", received_at=viejo))
    scheduler.task_retention()
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(ProbeNonce)) == 0
        assert s.scalar(select(func.count()).select_from(ProbeBatch)) == 0


# ------------------------------------------------------------------ Telegram: reintentos y límites
@pytest.fixture
def telegram(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "telegram_bot_token", "123:prueba")  # credencial simulada
    monkeypatch.setattr(cfg, "telegram_bot_username", "")
    monkeypatch.setattr(cfg, "telegram_chat_id", "99")
    now = utcnow()
    with session_scope() as s:
        svc = preparar(s, "telegram-fase1")
        inc = Incident(service_id=svc.id, started_at=now, peak_state="caido", alert_ready_at=now,
                       alert_checked_at=now, summary="Prueba")
        s.add(inc)
        s.flush()
        return inc.id, now


def respuestas(monkeypatch, plan, enviados):
    def api(method, payload):
        accion = plan.pop(0) if plan else 200
        if isinstance(accion, Exception):
            raise accion
        enviados.append((payload["chat_id"], accion))
        return httpx.Response(accion, request=httpx.Request("POST", "https://bot.example/"))

    monkeypatch.setattr(avisos, "_api", api)


def test_telegram_reintenta_tras_error_500_sin_duplicar(monkeypatch, telegram):
    iid, now = telegram
    enviados = []
    respuestas(monkeypatch, [500], enviados)
    monkeypatch.setattr(avisos, "utcnow", lambda: now)
    assert avisos.task_telegram() == {"avisos": 0}
    with session_scope() as s:
        assert aware(s.get(TelegramDelivery, (iid, "99")).retry_at) == now + timedelta(minutes=2)
    assert avisos.task_telegram() == {"avisos": 0}  # aún dentro de la espera: no reintenta
    later = now + timedelta(minutes=2, seconds=1)
    monkeypatch.setattr(avisos, "utcnow", lambda: later)
    with session_scope() as s:
        s.get(Incident, iid).alert_checked_at = later
    assert avisos.task_telegram() == {"avisos": 1}
    assert avisos.task_telegram() == {"avisos": 0}  # sin duplicado
    assert [c for c, code in enviados if code == 200] == ["99"]


def test_telegram_timeout_de_red_no_pierde_el_aviso(monkeypatch, telegram):
    iid, now = telegram
    enviados = []
    respuestas(monkeypatch, [httpx.ConnectTimeout("sin red")], enviados)
    monkeypatch.setattr(avisos, "utcnow", lambda: now)
    assert avisos.task_telegram() == {"avisos": 0}
    with session_scope() as s:
        row = s.get(TelegramDelivery, (iid, "99"))
        assert row.opened_at is None and row.retry_at is not None


def test_telegram_429_detiene_el_lote(monkeypatch, telegram):
    iid, now = telegram
    with session_scope() as s:
        from pulso.models import TelegramFollow
        for chat in ("1001", "1002"):
            s.add(TelegramFollow(chat_id=chat, service_id=s.get(Incident, iid).service_id, created_at=now - timedelta(hours=1)))
    monkeypatch.setattr(get_settings(), "telegram_bot_username", "EjemploPulsoBot")
    enviados = []

    def api(method, payload):
        req = httpx.Request("POST", "https://bot.example/")
        if method == "getUpdates":
            return httpx.Response(200, json={"result": []}, request=req)
        enviados.append(payload["chat_id"])
        return httpx.Response(429, request=req)

    monkeypatch.setattr(avisos, "_api", api)
    monkeypatch.setattr(avisos, "utcnow", lambda: now)
    assert avisos.task_telegram() == {"avisos": 0}
    assert len(enviados) == 1  # tras el primer 429 no insiste con los demás chats


def test_ensayo_telegram_no_usa_token_de_produccion():
    # conftest fuerza credenciales vacías: ninguna prueba puede tocar el bot real.
    import os
    assert os.environ["PULSO_TELEGRAM_BOT_TOKEN"] == ""


# ------------------------------------------------------------------ comandos de operación
def test_cli_sondas_alcance_detecta_slugs_inexistentes(monkeypatch, capsys):
    import sys as _sys

    from pulso import cli
    monkeypatch.setattr(get_settings(), "probe_scopes", {"cloudflare": ["khipu", "webpay-plus"]})
    monkeypatch.setattr(_sys, "argv", ["pulso", "sondas-alcance", "cloudflare"])
    with TestClient(app):  # carga el catálogo
        pass
    with pytest.raises(SystemExit):
        cli.main()
    assert json.loads(capsys.readouterr().out)["inexistentes"] == ["webpay-plus"]


def test_telegram_ensayo_se_niega_sin_bot_de_prueba_y_en_produccion(monkeypatch):
    from pulso import cli
    with pytest.raises(ValueError, match="bot y un chat DE PRUEBA"):
        cli.telegram_ensayo()
    monkeypatch.setattr(get_settings(), "env", "produccion")
    with pytest.raises(ValueError, match="Solo en desarrollo"):
        cli.telegram_ensayo()


def test_telegram_ensayo_con_api_simulada(monkeypatch):
    from pulso import cli
    cfg = get_settings()
    monkeypatch.setattr(cfg, "telegram_bot_token", "123:prueba")
    monkeypatch.setattr(cfg, "telegram_chat_id", "99")
    monkeypatch.setattr(cfg, "telegram_bot_username", "")
    enviados = []
    monkeypatch.setattr(avisos, "_api", lambda m, p: enviados.append(p["text"]) or httpx.Response(
        200, request=httpx.Request("POST", "https://bot.example/")))
    r = cli.telegram_ensayo()
    assert r == {"apertura": 1, "duplicados": 0, "cierre": 1, "entregas": 1, "ok": True}
    assert "interrupción confirmada" in enviados[0] and "recuperación confirmada" in enviados[1]
    with session_scope() as s:  # no deja rastros
        assert s.scalar(select(Service).where(Service.slug == "ensayo-telegram")) is None


def test_pagos_web_caida_no_es_procesamiento_de_pagos(redes):
    """Las sondas (incluida Cloudflare) miden el sitio web de Khipu; el procesamiento solo lo informa
    el componente oficial. Una caída web abre un incidente del sitio, no uno de pagos."""
    with session_scope() as s:
        khipu = s.scalar(select(Service).where(Service.slug == "khipu"))
        if khipu is None:  # el catálogo se carga al iniciar la app
            with TestClient(app):
                pass
            khipu = s.scalar(select(Service).where(Service.slug == "khipu"))
        s.add(Check(service_id=khipu.id, region="santiago", ts=utcnow() - timedelta(hours=2), kind="ok"))
        medir(s, khipu, "santiago", ["timeout"] * 3)
        medir(s, khipu, "cloudflare", ["timeout"] * 3)
        status.run(s)
        scopes = [i.scope for i in s.scalars(select(Incident).where(Incident.service_id == khipu.id))]
        assert scopes == [None]  # sitio web; sin incidente de "pagos" sin la fuente oficial


# ------------------------------------------------------------------ migración de las sondas Python a v2
@pytest.fixture
def vps(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "probe_secrets", {"santiago": "secreto-vps-0123456789abcdef"})
    monkeypatch.setattr(cfg, "probe_scopes", {})
    monkeypatch.setattr(cfg, "alert_probe_networks", {"santiago": "vultr"})
    with TestClient(app) as c:
        yield c


def test_sonda_python_v2_catalogo_completo_en_varios_lotes(vps):
    from concurrent.futures import ThreadPoolExecutor

    from pulso import checker

    sonda = checker.SondaV2(vps, "", "santiago", "secreto-vps-0123456789abcdef")
    objetivos = sonda.objetivos()
    with session_scope() as s:
        activos = s.scalar(select(func.count()).select_from(Service).where(Service.active.is_(True)))
    assert len(objetivos) == activos > checker.LOTE_V2  # todo el catálogo, más de un lote
    falso = lambda url: checker.Result(kind="ok", status_code=200, latency_ms=50, detail="HTTP 200",  # noqa: E731
                                       cdn="cloudflare" if "github" in url else None)
    with ThreadPoolExecutor(4) as pool:
        r = checker.ciclo_v2(sonda, objetivos, pool, check=falso)
    assert r["guardados"] == activos and r["rechazados"] == 0
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Check).where(Check.region == "santiago")) == activos
        assert s.scalar(select(func.count()).select_from(ProbeBatch)) == -(-activos // checker.LOTE_V2)
        assert s.get(ProbeState, "santiago").heartbeat["estado"] == "ok"
        from pulso.models import Dependency
        github = s.scalar(select(Service.id).where(Service.slug == "github"))
        assert s.scalar(select(Dependency.provider_key).where(Dependency.service_id == github, Dependency.kind == "cdn")) == "cloudflare"


def test_reloj_adelantado_3_min_se_corrige(vps, monkeypatch):
    """El PC del operador va ~3 min adelantado: sus mediciones no deben rechazarse como del futuro."""
    from pulso import checker

    adelanto = 180
    sonda = checker.SondaV2(vps, "", "santiago", "secreto-vps-0123456789abcdef", reloj=lambda: time.time() + adelanto)
    khipu = ids("khipu")[0]
    medido_pc = utcnow() + timedelta(seconds=adelanto)  # hora según el reloj del PC
    res = checker.Result(kind="ok", status_code=200, latency_ms=40, detail="HTTP 200")
    g, r = sonda.enviar([({"id": khipu}, res, medido_pc, time.monotonic())])
    assert (g, r) == (1, 0)
    with session_scope() as s:
        c = s.scalar(select(Check).where(Check.region == "santiago"))
        assert abs((aware(c.ts) - utcnow()).total_seconds()) < 20  # corregida a la hora del central
    sonda.latido("ok", 1, 10)
    with session_scope() as s:
        assert 170 <= -s.get(ProbeState, "santiago").heartbeat["desfase_reloj_s"] <= 190


def test_sonda_migrada_ya_no_entra_por_el_protocolo_antiguo(vps):
    import hmac
    cfg = get_settings()
    h = {"X-Pulso-Region": "santiago",
         "X-Pulso-Firma": hmac.new(cfg.checker_token.encode(), b"santiago", "sha256").hexdigest()}
    assert vps.get("/api/interno/objetivos", headers=h).status_code == 403
    assert vps.post("/api/interno/resultados", json=[], headers=h).status_code == 403


def test_reloj_que_salta_no_produce_rechazos(vps):
    """Docker Desktop: el reloj salta durante el ciclo. La antigüedad monotónica manda sobre la hora."""
    from pulso import checker

    sonda = checker.SondaV2(vps, "", "santiago", "secreto-vps-0123456789abcdef")
    khipu, banco = ids("khipu", "bancoestado")
    res = checker.Result(kind="ok", status_code=200, latency_ms=40, detail="HTTP 200")
    saltado = utcnow() + timedelta(minutes=4)  # hora absoluta absurda (reloj adelantado a mitad del ciclo)
    assert sonda.enviar([({"id": khipu}, res, saltado, time.monotonic()),
                         ({"id": banco}, res, saltado, time.monotonic() - 20)]) == (2, 0)
    with session_scope() as s:
        horas = sorted(aware(c.ts) for c in s.scalars(select(Check).where(Check.region == "santiago")))
        assert all(abs((h - utcnow()).total_seconds()) < 40 for h in horas)
        assert (horas[1] - horas[0]).total_seconds() >= 19  # conserva la antigüedad relativa


def test_antiguedad_excesiva_se_rechaza(cf):
    khipu = ids("khipu")[0]
    viejo = {**resultado(khipu), "antiguedad_ms": 20 * 60 * 1000}
    r = post(cf, "/api/interno/v2/resultados", lote([viejo])).json()
    assert r["rechazados"] == 1 and r["motivos"] == {"antiguo": 1}


def test_fechas_se_muestran_en_hora_de_chile():
    """Se guarda en UTC; se muestra en hora de Chile (también en el día del cambio de horario)."""
    from datetime import datetime, timezone

    from pulso.web.app import _fmt
    assert _fmt(datetime(2026, 11, 23, 20, 0, tzinfo=timezone.utc)) == "23-11-2026 17:00"   # verano: UTC−3
    assert _fmt(datetime(2026, 7, 15, 20, 0, tzinfo=timezone.utc)) == "15-07-2026 16:00"    # invierno: UTC−4
    # Noche del cambio de horario (abril): dos instantes UTC distintos que en Chile se leen igual.
    # Por eso el motor compara en UTC y solo la pantalla usa hora de Chile.
    a = datetime(2026, 4, 5, 2, 30, tzinfo=timezone.utc)
    b = datetime(2026, 4, 5, 3, 30, tzinfo=timezone.utc)
    assert a < b and _fmt(a) == _fmt(b) == "04-04-2026 23:30"


def test_ninguna_funcion_asincrona_usa_la_base_directamente():
    """Regresión del incidente del 23-11-2026: una función `async def` que hace consultas bloqueantes
    congela el único bucle de eventos; con dos peticiones compitiendo por un candado, la web quedó
    colgada 15 horas. Toda consulta debe ir en funciones normales o vía run_in_threadpool."""
    import ast
    import pathlib

    prohibidas = {"execute", "scalar", "scalars", "get", "add", "add_all", "flush", "query", "merge", "commit"}
    hallazgos = []
    for archivo in pathlib.Path("pulso/web").glob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, ast.AsyncFunctionDef) or funcion.name == "lifespan":
                continue  # lifespan corre una vez al arrancar, antes de atender visitas
            for nodo in ast.walk(funcion):
                if isinstance(nodo, ast.With) and any("session_scope" in ast.unparse(i.context_expr) for i in nodo.items):
                    hallazgos.append(f"{archivo.name}:{funcion.name} usa session_scope")
                if (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
                        and isinstance(nodo.func.value, ast.Name) and nodo.func.value.id in {"db", "s", "session"}
                        and nodo.func.attr in prohibidas):
                    hallazgos.append(f"{archivo.name}:{funcion.name} llama {nodo.func.value.id}.{nodo.func.attr}()")
    assert not hallazgos, hallazgos


def test_postgres_con_tiempos_maximos(monkeypatch):
    from pulso import db as dbmod

    capturado = {}
    monkeypatch.setattr(dbmod, "create_engine", lambda url, **kw: capturado.update(kw) or object())
    monkeypatch.setattr(dbmod, "sessionmaker", lambda *a, **k: None)
    dbmod.init_engine("postgresql+psycopg://u:p@localhost/x")
    opciones = capturado["connect_args"]["options"]
    assert "lock_timeout" in opciones and "idle_in_transaction_session_timeout" in opciones
    monkeypatch.undo()
    dbmod.init_engine(get_settings().database_url)  # deja el motor de pruebas como estaba
