"""Taxonomía de evidencias, consenso con restricciones, circuit breaker, failover y métricas."""
import random
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pulso import breaker, evidencia, sondas, status
from pulso.config import get_settings
from pulso.db import session_scope, utcnow
from pulso.models import Check, ProbeBreaker, Service
from pulso.web.app import app
from test_fase1 import firmar, ids, lote, post, resultado
from test_status import mk_service, regions, seen_ok, state_of

REDES = {"santiago": "vultr", "santiago-hogar": "hogar", "cloudflare": "cloudflare"}
SECRETO_CASA = "secreto-de-casa-0123456789abcdef"


def medir(s, svc, region, kind, code=None, detail="", minutos=0):
    s.add(Check(service_id=svc.id, region=region, ts=utcnow() - timedelta(seconds=5 + 60 * minutos), kind=kind,
                status_code=code, latency_ms=300 if kind in ("ok", "bloqueado") else None,
                detail=detail or ("HTTP 200" if kind == "ok" else f"HTTP {code}" if code else kind)))


# ------------------------------------------------------------------ taxonomía
@pytest.mark.parametrize("kind,code,detalle,esperado", [
    ("ok", 200, "HTTP 200", evidencia.HEALTHY),
    ("bloqueado", 403, "HTTP 403: filtra robots", evidencia.ACCESS_RESTRICTED),
    ("bloqueado", 403, "HTTP 403: filtra robots (reto de Cloudflare (cf-mitigated))", evidencia.BOT_CHALLENGE),
    ("bloqueado", 200, "HTTP 503: página anti-robots", evidencia.BOT_CHALLENGE),
    ("bloqueado", 401, "HTTP 401", evidencia.AUTH_REQUIRED),
    ("bloqueado", 429, "HTTP 429", evidencia.RATE_LIMITED),
    ("bloqueado", 403, "HTTP 403: filtra robots (Retry-After 120)", evidencia.RATE_LIMITED),
    ("http_4xx", 404, "HTTP 404", evidencia.ENDPOINT_NOT_FOUND),
    ("http_4xx", 400, "HTTP 400", evidencia.ACCESS_RESTRICTED),
    ("http_5xx", 500, "HTTP 500", evidencia.SERVER_ERROR),
    ("http_5xx", 502, "HTTP 502", evidencia.UPSTREAM_ERROR),
    ("http_5xx", 503, "HTTP 503", evidencia.UPSTREAM_ERROR),
    ("timeout", None, "", evidencia.TIMEOUT), ("dns", None, "", evidencia.DNS_ERROR),
    ("tls", None, "", evidencia.TLS_ERROR), ("conexion", None, "", evidencia.CONNECTION_ERROR),
    ("otro", None, "", evidencia.UNKNOWN), ("raro", None, "", evidencia.UNKNOWN),
])
def test_clasificacion(kind, code, detalle, esperado):
    assert evidencia.clasificar(kind, code, detalle).codigo == esperado


def test_un_403_no_se_asume_de_cloudflare():
    sin_pistas = evidencia.clasificar("bloqueado", 403, "HTTP 403: filtra robots")
    con_pistas = evidencia.clasificar("bloqueado", 403, "HTTP 403: filtra robots (sitio protegido por Cloudflare)")
    assert "Cloudflare" not in sin_pistas.motivo and "Cloudflare" in con_pistas.motivo
    assert sin_pistas.restringida and not sin_pistas.falla_del_servicio
    assert evidencia.retry_after("HTTP 429 (Retry-After 90)") == 90 and evidencia.retry_after("HTTP 429") is None


def test_hay_14_evidencias_y_cada_una_tiene_motivo():
    assert len(evidencia.TODAS) == 14 and set(evidencia.MOTIVO) == set(evidencia.TODAS)


# ------------------------------------------------------------------ consenso
def _estado(monkeypatch, escenario):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    with session_scope() as s:
        svc = mk_service(s, "ebay")
        regions(s, "santiago", "santiago-hogar", "cloudflare")
        seen_ok(s, svc)
        for region, (kind, code) in escenario.items():
            for m in range(3):
                medir(s, svc, region, kind, code, minutos=m)
        status.run(s)
        st = state_of(s, svc)
        return st.state, st.reasons, st.regions, evidencia.resumen(st.regions, sondas.red)


def test_ebay_cloudflare_403_y_las_demas_redes_200(monkeypatch):
    estado, motivos, regiones, resumen = _estado(monkeypatch, {
        "cloudflare": ("bloqueado", 403), "santiago": ("ok", 200), "santiago-hogar": ("ok", 200)})
    assert estado == "operativo"                      # el 403 aislado no es una caída ni un problema
    assert regiones["cloudflare"]["estado"] == "restringido" and regiones["cloudflare"]["evidencia"] == "ACCESS_RESTRICTED"
    assert "Responde con normalidad desde 2 redes" in " ".join(motivos)   # la red restringida no suma
    assert resumen["nivel"] == "confirmado" and resumen["redes_que_corroboran"] == 2
    assert resumen["redes_restringidas"] == 1 and resumen["confianza"] == "alta"


def test_una_sola_red_exitosa_no_es_confirmacion_multisonda(monkeypatch):
    estado, motivos, _, resumen = _estado(monkeypatch, {"cloudflare": ("bloqueado", 403), "santiago": ("ok", 200)})
    assert estado == "operativo" and resumen["nivel"] == "parcial" and resumen["redes_que_corroboran"] == 1
    assert resumen["confianza"] == "media" and "desde 1 red" in " ".join(motivos)


def test_todas_las_redes_restringidas_es_alcanzable_con_verificacion_limitada(monkeypatch):
    estado, motivos, _, resumen = _estado(monkeypatch, {
        "cloudflare": ("bloqueado", 403), "santiago": ("bloqueado", 429), "santiago-hogar": ("bloqueado", 403)})
    assert estado == "operativo" and "monitoreo restringido" in motivos[0]   # alcanzable, pero sin verificar contenido
    assert resumen["nivel"] == "restringido" and resumen["confianza"] == "limitada"
    assert resumen["redes_que_corroboran"] == 0     # y nunca se presenta como confirmación multisonda


def test_restringido_no_suma_a_una_caida_pero_tampoco_la_impide(monkeypatch):
    estado, _, _, resumen = _estado(monkeypatch, {
        "cloudflare": ("bloqueado", 403), "santiago": ("timeout", None), "santiago-hogar": ("timeout", None)})
    assert estado == "caido" and resumen["nivel"] == "incidente"   # 2 redes reales fallan; la 3.ª no cuenta


def test_una_falla_real_con_el_resto_restringido_no_es_incidente(monkeypatch):
    estado, _, _, resumen = _estado(monkeypatch, {
        "cloudflare": ("bloqueado", 403), "santiago": ("timeout", None), "santiago-hogar": ("bloqueado", 403)})
    assert estado != "caido" and resumen["nivel"] == "parcial"   # una sola red con falla no confirma nada


def test_sonda_desconectada_no_es_un_fallo_del_servicio(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    with session_scope() as s:
        svc = mk_service(s, "ebay")
        regions(s, "santiago", "santiago-hogar")   # cloudflare no está registrada ni mide
        seen_ok(s, svc)
        for r in ("santiago", "santiago-hogar"):
            for m in range(3):
                medir(s, svc, r, "ok", 200, minutos=m)
        status.run(s)
        assert state_of(s, svc).state == "operativo"


def test_dos_sondas_de_una_misma_red_no_son_evidencias_independientes():
    regs = {"santiago": {"estado": "operativo"}, "santiago-vps2": {"estado": "operativo"}}
    mismas = evidencia.resumen(regs, lambda r: "vultr")
    distintas = evidencia.resumen(regs, lambda r: r)
    assert mismas["nivel"] == "parcial" and mismas["redes_que_corroboran"] == 1
    assert distintas["nivel"] == "confirmado" and distintas["redes_que_corroboran"] == 2


# ------------------------------------------------------------------ circuit breaker
def _restringida(s, svc_id, probe, ahora, detalle="HTTP 403"):
    return breaker.registrar(s, svc_id, probe, evidencia.clasificar("bloqueado", 403, detalle), ahora, random.Random(1))


def test_breaker_abre_tras_restricciones_persistentes_y_se_recupera(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "breaker_threshold", 3)
    monkeypatch.setattr(cfg, "breaker_base_cooldown_seconds", 300)
    ahora = utcnow()
    with session_scope() as s:
        svc = mk_service(s, "ebay")
        for _ in range(2):
            assert _restringida(s, svc.id, "cloudflare", ahora).state == "CLOSED"
        assert _restringida(s, svc.id, "cloudflare", ahora).state == "OPEN"
        assert not breaker.permitido(s, svc.id, "cloudflare", ahora + timedelta(seconds=100))
        # cooldown cumplido (con jitter ≤ 20 %): una sola prueba en HALF_OPEN
        assert breaker.permitido(s, svc.id, "cloudflare", ahora + timedelta(seconds=400))
        assert breaker.obtener(s, svc.id, "cloudflare").state == "HALF_OPEN"
        # sigue restringida: vuelve a OPEN y espera más (retroceso exponencial)
        fila = _restringida(s, svc.id, "cloudflare", ahora + timedelta(seconds=400))
        assert fila.state == "OPEN" and fila.opened_count == 2
        assert (fila.next_attempt_at - (ahora + timedelta(seconds=400))).total_seconds() >= 0.8 * 600
        # recupera sola: la prueba responde bien
        breaker.permitido(s, svc.id, "cloudflare", ahora + timedelta(hours=2))
        breaker.registrar(s, svc.id, "cloudflare", evidencia.clasificar("ok", 200, ""), ahora + timedelta(hours=2))
        fila = breaker.obtener(s, svc.id, "cloudflare")
        assert fila.state == "CLOSED" and fila.consecutive == 0


def test_breaker_respeta_retry_after_y_es_por_servicio_y_sonda(monkeypatch):
    monkeypatch.setattr(get_settings(), "breaker_threshold", 1)
    ahora = utcnow()
    with session_scope() as s:
        a, b = mk_service(s, "a"), mk_service(s, "b")
        fila = _restringida(s, a.id, "cloudflare", ahora, "HTTP 429 (Retry-After 600)")
        assert fila.state == "OPEN" and (fila.next_attempt_at - ahora).total_seconds() == 600
        assert breaker.permitido(s, b.id, "cloudflare", ahora)          # otro servicio, misma sonda: sigue
        assert breaker.permitido(s, a.id, "santiago", ahora)            # mismo servicio, otra sonda: sigue
        assert not breaker.permitido(s, a.id, "cloudflare", ahora)


def test_una_caida_real_no_abre_el_breaker(monkeypatch):
    monkeypatch.setattr(get_settings(), "breaker_threshold", 1)
    with session_scope() as s:
        svc = mk_service(s, "a")
        for kind in ("timeout", "dns", "http_5xx"):
            breaker.registrar(s, svc.id, "santiago", evidencia.clasificar(kind, 500 if kind == "http_5xx" else None, ""))
        assert breaker.obtener(s, svc.id, "santiago").state == "CLOSED"


# ------------------------------------------------------------------ failover (protocolo v2 de la sonda de casa)
@pytest.fixture
def casa(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "probe_secrets", {"santiago-hogar": SECRETO_CASA})
    monkeypatch.setattr(cfg, "probe_scopes", {})
    monkeypatch.setattr(cfg, "probe_modes", {})
    monkeypatch.setattr(cfg, "probe_exclude", {"santiago-hogar": ["servicio-vetado", "ebay"]})
    monkeypatch.setattr(cfg, "probe_fallback", {"santiago-hogar": ["ebay"]})
    monkeypatch.setattr(cfg, "alert_probe_networks", REDES)
    with TestClient(app) as c:
        yield c


def _objetivos(c):
    h = firmar("GET", "/api/interno/v2/objetivos", secreto=SECRETO_CASA, probe="santiago-hogar")
    r = c.get("/api/interno/v2/objetivos", headers=h)
    assert r.status_code == 200
    return {x["slug"] for x in r.json()["lote"]}


def test_el_veto_se_aplica_tambien_en_el_protocolo_v2(casa):
    slugs = _objetivos(casa)
    assert "bancoestado" in slugs and "tribunal-constitucional" not in slugs   # vetado: no se mide nunca
    assert "ebay" not in slugs                                                  # respaldo: sin restricción, no se pide
    tc = ids("tribunal-constitucional")[0]
    r = post(casa, "/api/interno/v2/resultados", lote([resultado(tc)]), secreto=SECRETO_CASA, probe="santiago-hogar")
    assert r.json()["guardados"] == 0 and r.json()["motivos"] == {"fuera_de_alcance": 1}


def test_failover_pide_a_la_sonda_de_casa_solo_si_otra_red_esta_restringida(casa):
    ebay = ids("ebay")[0]
    with session_scope() as s:
        s.add(Check(service_id=ebay, region="cloudflare", ts=utcnow() - timedelta(minutes=1), kind="bloqueado",
                    status_code=403, detail="HTTP 403: filtra robots"))
    assert "ebay" in _objetivos(casa)                 # segunda opinión desde la red residencial autorizada
    assert "ebay" not in _objetivos(casa)             # no se repite antes del intervalo: sin bucles ni sobrecarga
    with session_scope() as s:
        assert s.get(ProbeBreaker, (ebay, "santiago-hogar")).failovers == 1
    r = post(casa, "/api/interno/v2/resultados", lote([resultado(ebay)]), secreto=SECRETO_CASA, probe="santiago-hogar")
    assert r.json()["guardados"] == 1                 # el resultado de respaldo sí se acepta


def test_sin_restriccion_no_hay_failover(casa):
    ebay = ids("ebay")[0]
    with session_scope() as s:
        s.add(Check(service_id=ebay, region="cloudflare", ts=utcnow(), kind="ok", status_code=200, detail="HTTP 200"))
    assert "ebay" not in _objetivos(casa)


def test_breaker_abierto_saca_el_servicio_del_lote(casa, monkeypatch):
    monkeypatch.setattr(get_settings(), "breaker_threshold", 1)
    be = ids("bancoestado")[0]
    with session_scope() as s:
        breaker.registrar(s, be, "santiago-hogar", evidencia.clasificar("bloqueado", 403, ""), utcnow(), random.Random(1))
    slugs = _objetivos(casa)
    assert "bancoestado" not in slugs and "entel" in slugs   # en pausa solo para esa sonda; mide todo lo demás


# ------------------------------------------------------------------ métricas y ficha
def test_metricas_de_la_red_de_sondas():
    with TestClient(app) as c:
        be = ids("bancoestado")[0]
        with session_scope() as s:
            for _ in range(4):
                s.add(Check(service_id=be, region="cloudflare", ts=utcnow(), kind="bloqueado", status_code=403,
                            detail="HTTP 403: filtra robots"))
            s.add(Check(service_id=be, region="santiago", ts=utcnow(), kind="ok", status_code=200, latency_ms=400,
                        detail="HTTP 200"))
        d = c.get("/api/metricas").json()
        assert d["restricciones_por_sonda"]["cloudflare"]["tasa_restriccion"] == 1.0
        assert d["restricciones_por_sonda"]["santiago"]["latencia_ms"]["mediana"] == 400
        assert d["restricciones_por_servicio_y_sonda"][0]["servicio"] == "bancoestado"
        assert {"cobertura_efectiva", "failover", "circuit_breakers", "falsos_positivos_evitados"} <= set(d)
        assert d["falsos_positivos_evitados"] >= 4


def test_ficha_muestra_el_motivo_y_la_confianza(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    with TestClient(app) as c:
        with session_scope() as s:
            svc = s.scalar(select(Service).where(Service.slug == "ebay"))
            regions(s, "santiago", "santiago-hogar", "cloudflare")
            seen_ok(s, svc)
            medir(s, svc, "cloudflare", "bloqueado", 403, "HTTP 403: filtra robots (sitio protegido por Cloudflare)")
            medir(s, svc, "santiago", "ok", 200)
            medir(s, svc, "santiago-hogar", "ok", 200)
            status.run(s)
        html = c.get("/s/ebay").text
        assert "Confianza de la verificación" in html and "Disponibilidad confirmada por varias redes" in html
        assert "Restringido: el sitio rechaza el acceso" in html


# ------------------------------------------------------------------ capa de red: alcanzable aunque el sitio proteja su contenido
def test_la_sonda_anota_la_capa_de_red_cuando_el_sitio_rechaza_http(monkeypatch):
    from pulso import checker
    llamadas = []
    monkeypatch.setattr(checker, "_handshake", lambda host, timeout=6.0: llamadas.append(host) or True)
    checker._capa_red.clear()
    res = checker.Result(kind="bloqueado", status_code=403, detail="HTTP 403: filtra robots")
    checker.anotar_capa_red(res, "www.sitio.cl", ahora=lambda: 100.0)
    assert res.detail.endswith("; red:ok") and evidencia.clasificar("bloqueado", 403, res.detail).capa_red is True
    otra = checker.Result(kind="bloqueado", status_code=403, detail="HTTP 403")
    checker.anotar_capa_red(otra, "www.sitio.cl", ahora=lambda: 160.0)       # dentro del TTL: no repite el handshake
    assert llamadas == ["www.sitio.cl"] and otra.detail.endswith("red:ok")
    checker.anotar_capa_red(otra, "www.sitio.cl", ahora=lambda: 100.0 + checker.CAPA_RED_TTL + 1)
    assert llamadas == ["www.sitio.cl", "www.sitio.cl"]                       # pasado el TTL, sí
    monkeypatch.setattr(checker, "_handshake", lambda host, timeout=6.0: (_ for _ in ()).throw(OSError("sin ruta")))
    caido = checker.Result(kind="bloqueado", status_code=403, detail="HTTP 403")
    checker.anotar_capa_red(caido, "otro.cl", ahora=lambda: 1.0)
    assert caido.detail.endswith("red:fallo") and evidencia.clasificar("bloqueado", 403, caido.detail).capa_red is False


def test_todas_las_redes_restringidas_pero_alcanzables_se_ven_como_alcanzable(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    with session_scope() as s:
        svc = mk_service(s, "banco-x")
        regions(s, "santiago", "santiago-hogar", "cloudflare")
        seen_ok(s, svc)
        for r in ("santiago", "santiago-hogar"):
            for m in range(3):
                medir(s, svc, r, "bloqueado", 403, "HTTP 403: filtra robots; red:ok", minutos=m)
        for m in range(3):
            medir(s, svc, "cloudflare", "bloqueado", 403, "HTTP 403: filtra robots", minutos=m)   # esta no comprobó la red
        status.run(s)
        st = state_of(s, svc)
        resumen = evidencia.resumen(st.regions, sondas.red)
    assert st.state == "operativo" and "Alcanzable desde 2 redes" in st.reasons[0]
    assert resumen["nivel"] == "alcanzable" and resumen["confianza"] == "media" and resumen["redes_alcanzables"] == 2
    assert "sin datos" not in " ".join(st.reasons).lower() and "no verificado" not in " ".join(st.reasons).lower()


def test_ficha_de_un_sitio_alcanzable_dice_que_se_verifico_a_nivel_de_red(monkeypatch):
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    with TestClient(app) as c:
        with session_scope() as s:
            svc = s.scalar(select(Service).where(Service.slug == "bci"))
            regions(s, "santiago", "santiago-hogar")
            seen_ok(s, svc)
            for r in ("santiago", "santiago-hogar"):
                for m in range(3):
                    medir(s, svc, r, "bloqueado", 403, "HTTP 403: filtra robots; red:ok", minutos=m)
            status.run(s)
        html = c.get("/s/bci").text
    assert "Alcanzable: conexión y certificado verificados" in html and "2 redes lo corroboran" in html
    assert "conexión y certificado correctos" in html


def test_metodologia_explica_el_alcanzable_y_como_reconocer_a_las_sondas():
    with TestClient(app) as c:
        html = c.get("/metodologia").text
    assert "Alcanzable" in html and "Para equipos de seguridad" in html
    assert "isdownMonitor/1.0" in html and "<IP-del-servidor>" in html and "/terminos" in html
    assert "186.103" not in html  # la IP de la sonda residencial no se publica


def test_pausar_un_sitio_que_nos_rechaza_no_lo_deja_sin_datos(monkeypatch):
    """Con el breaker abierto las sondas no miden a propósito; su última evidencia sigue valiendo."""
    monkeypatch.setattr(get_settings(), "alert_probe_networks", REDES)
    monkeypatch.setattr(get_settings(), "breaker_threshold", 1)
    with session_scope() as s:
        svc = mk_service(s, "banco-pausado")
        regions(s, "santiago", "santiago-hogar")
        seen_ok(s, svc)
        for r in ("santiago", "santiago-hogar"):
            medir(s, svc, r, "bloqueado", 403, "HTTP 403: filtra robots; red:ok", minutos=12)   # más viejo que la ventana de 8 min
            breaker.registrar(s, svc.id, r, evidencia.clasificar("bloqueado", 403, ""), utcnow(), random.Random(1))
        status.run(s)
        st = state_of(s, svc)
        resumen = evidencia.resumen(st.regions, sondas.red)
    assert st.state == "operativo" and "Alcanzable desde 2 redes" in st.reasons[0]
    assert resumen["nivel"] == "alcanzable"
