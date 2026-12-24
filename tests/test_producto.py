"""Producto en autoservicio: Mi radar, alertas por Telegram, widgets, API v1, analítica y SEO."""
import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pulso import analitica, avisos, limites, publico
from pulso.config import get_settings
from pulso.db import session_scope, utcnow
from pulso.models import (Check, EventoDiario, Incident, Region, Service, ServiceState, TelegramChat, TelegramDelivery,
                          TelegramFollow, TelegramLink)
from pulso.web.app import app
from pulso.web.producto import hash_token

ORIGEN = {"Origin": "http://testserver"}


@pytest.fixture(autouse=True)
def limpio():
    for lim in (limites.API, limites.EMBED, limites.EVENTOS, limites.VINCULOS):
        lim.reiniciar()
    limites.CACHE.limpiar()
    analitica.reiniciar()
    yield


@pytest.fixture
def c():
    with TestClient(app) as cliente:
        yield cliente


def sid(slug):
    with session_scope() as s:
        return s.scalar(select(Service.id).where(Service.slug == slug))


def poner_estado(slug, estado, medido=True, region="santiago"):
    with session_scope() as s:
        i = s.scalar(select(Service.id).where(Service.slug == slug))
        s.merge(ServiceState(service_id=i, state=estado, reasons=["Motivo de prueba."], since=utcnow(), updated_at=utcnow()))
        if medido:
            reg = s.get(Region, region) or Region(name=region)
            reg.last_seen_at = utcnow()
            s.add(reg)
            s.add(Check(service_id=i, region=region, ts=utcnow() - timedelta(seconds=20), kind="ok"))
        return i


# ------------------------------------------------------------------ estado público (núcleo común)
@pytest.mark.parametrize("estado,categoria", [("operativo", "responde"), ("caido", "incidente"), ("problemas", "parcial"),
                                              ("degradado", "parcial"), ("desconocido", "sin_datos")])
def test_categorias_publicas(c, estado, categoria):
    poner_estado("bancoestado", estado)
    with session_scope() as s:
        svc = s.scalar(select(Service).where(Service.slug == "bancoestado"))
        d = publico.resumen(s, [svc], utcnow())[svc.id]
    assert d["categoria"] == categoria


def test_responde_sin_medicion_fresca_es_sin_datos(c):
    """Un "operativo" viejo, sin mediciones recientes, no se afirma como "responde"."""
    poner_estado("bancoestado", "operativo", medido=False)
    r = c.get("/api/v1/servicios/bancoestado").json()
    assert r["categoria"] == "sin_datos" and "No garantiza" not in r["aclaracion"]


def test_responde_aclara_que_no_garantiza_funciones(c):
    poner_estado("bancoestado", "operativo")
    r = c.get("/api/v1/servicios/bancoestado").json()
    assert r["categoria"] == "responde" and "No garantiza que todas sus funciones operen" in r["aclaracion"]
    assert r["evidencia"]["redes_con_medicion_fresca"] == 1


# ------------------------------------------------------------------ Mi radar
def test_radar_respeta_orden_limite_y_desconocidos(c):
    pedidos = ",".join(["khipu", "bancoestado", "no-existe", "KHIPU", "<script>"] + [f"x{i}" for i in range(40)])
    r = c.get("/api/v1/radar", params={"servicios": pedidos}).json()
    assert [s["slug"] for s in r["servicios"]] == ["khipu", "bancoestado"]
    assert "no-existe" in r["no_encontrados"] and "<script>" not in json.dumps(r)
    assert len(r["servicios"]) + len(r["no_encontrados"]) <= 30


def test_radar_no_expone_datos_internos(c):
    poner_estado("bancoestado", "caido")
    texto = c.get("/api/v1/radar", params={"servicios": "bancoestado"}).text
    for prohibido in ("ip_hash", "chat_id", "telegram", "secreto", "token", "regions"):
        assert prohibido not in texto


def test_pagina_mi_radar_sin_indexar_y_favoritos_redirige(c):
    r = c.get("/mi-radar")
    assert r.status_code == 200 and 'name="robots" content="noindex' in r.text and "data-radar" in r.text
    assert "Todavía no tienes servicios favoritos" in r.text
    assert c.get("/favoritos", follow_redirects=False).headers["location"] == "/mi-radar"


def test_ficha_ofrece_agregar_al_radar_y_widget(c):
    html = c.get("/s/bancoestado").text
    assert "Agregar a mi radar" in html and "/widgets?servicio=bancoestado" in html


# ------------------------------------------------------------------ alertas en autoservicio (Telegram)
@pytest.fixture
def bot(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "telegram_bot_token", "123:prueba")  # credencial simulada
    monkeypatch.setattr(cfg, "telegram_bot_username", "EjemploPulsoBot")
    monkeypatch.setattr(cfg, "telegram_chat_id", "99")
    monkeypatch.setattr(cfg, "public_alerts", True)
    return cfg


def crear_vinculo(c, servicios):
    return c.post("/api/alertas/vinculo", content=json.dumps({"servicios": servicios}),
                  headers={**ORIGEN, "Content-Type": "application/json"})


def token_de(url):
    return url.split("start=v_", 1)[1]


def comando(chat, texto, now=None):
    with session_scope() as s:
        return avisos._command(s, chat, texto, now or utcnow(), "EjemploPulsoBot")


def test_alertas_apagadas_por_defecto(c):
    assert get_settings().public_alerts is False
    assert crear_vinculo(c, ["bancoestado"]).status_code == 404
    assert "Seguir por Telegram" not in c.get("/s/bancoestado").text
    assert "data-radar-alertas" not in c.get("/mi-radar").text


def test_vinculo_crea_suscripciones_una_sola_vez(c, bot):
    r = crear_vinculo(c, ["bancoestado", "khipu", "no-existe"])
    assert r.status_code == 200 and r.json()["servicios"] == 2
    url = r.json()["url"]
    assert url.startswith("https://t.me/EjemploPulsoBot?start=v_") and len(url.split("start=")[1]) <= 64
    token = token_de(url)
    with session_scope() as s:
        assert s.get(TelegramLink, token) is None  # solo se guarda el hash
        assert s.get(TelegramLink, hash_token(token)) is not None
    respuesta = comando("555", f"/start v_{token}")
    assert "Ahora sigues" in respuesta and "BancoEstado" in respuesta
    assert "ya no es válido" in comando("556", f"/start v_{token}")  # reutilizado por otro chat
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(TelegramFollow).where(TelegramFollow.chat_id == "555")) == 2
        assert s.scalar(select(func.count()).select_from(TelegramFollow).where(TelegramFollow.chat_id == "556")) == 0


def test_vinculo_vencido_e_invalido(c, bot):
    token = token_de(crear_vinculo(c, ["bancoestado"]).json()["url"])
    assert "ya no es válido" in comando("555", f"/start v_{token}", now=utcnow() + timedelta(minutes=16))
    assert "ya no es válido" in comando("555", "/start v_" + "x" * 32)
    assert comando("555", "/start v_<script>") is not None  # no rompe: cae en la ayuda


def test_vinculo_sin_duplicados_y_con_maximo(c, bot):
    t1 = token_de(crear_vinculo(c, ["bancoestado"]).json()["url"])
    comando("555", f"/start v_{t1}")
    t2 = token_de(crear_vinculo(c, ["bancoestado"]).json()["url"])
    assert "Ya seguías" in comando("555", f"/start v_{t2}")
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(TelegramFollow).where(TelegramFollow.chat_id == "555")) == 1


def test_vinculo_rechaza_otro_origen_y_abuso(c, bot):
    r = c.post("/api/alertas/vinculo", content=json.dumps({"servicios": ["bancoestado"]}),
               headers={"Origin": "https://malo.example", "Content-Type": "application/json"})
    assert r.status_code == 403
    codigos = [crear_vinculo(c, ["bancoestado"]).status_code for _ in range(7)]
    assert codigos[:5] == [200] * 5 and 429 in codigos[5:]
    assert crear_vinculo(c, []).status_code in (422, 429)


def test_pausa_y_reanudar(c, bot, monkeypatch):
    sid_be = sid("bancoestado")
    comando("555", f"/start v_{token_de(crear_vinculo(c, ['bancoestado']).json()['url'])}")
    assert "pausa" in comando("555", "/pausar")
    now = utcnow()
    enviados = []
    monkeypatch.setattr(avisos, "_api", lambda m, p: (enviados.append(p["chat_id"]), httpx.Response(
        200, json={"result": []}, request=httpx.Request("POST", "https://bot.example/")))[1])
    monkeypatch.setattr(avisos, "utcnow", lambda: now + timedelta(minutes=1))
    with session_scope() as s:
        s.add(Incident(service_id=sid_be, started_at=now, peak_state="caido", alert_ready_at=now + timedelta(seconds=30),
                       alert_checked_at=now + timedelta(minutes=1), summary="Prueba"))
    avisos.task_telegram()
    assert "555" not in enviados and "99" in enviados  # el chat en pausa no recibe; el operador sí
    comando("555", "/reanudar")
    with session_scope() as s:
        assert s.get(TelegramChat, "555").paused_at is None


def test_incidente_en_curso_al_suscribirse_se_informa_y_recibe_cierre(c, bot, monkeypatch):
    sid_be = sid("bancoestado")
    now = utcnow()
    with session_scope() as s:
        inc = Incident(service_id=sid_be, started_at=now - timedelta(minutes=20), peak_state="caido",
                       alert_ready_at=now - timedelta(minutes=15), alert_checked_at=now, summary="Prueba")
        s.add(inc)
        s.flush()
        iid = inc.id
    texto = comando("777", f"/start v_{token_de(crear_vinculo(c, ['bancoestado']).json()['url'])}")
    assert "incidente en curso" in texto
    enviados = []
    monkeypatch.setattr(avisos, "_api", lambda m, p: (enviados.append((p["chat_id"], p["text"])), httpx.Response(
        200, json={"result": []}, request=httpx.Request("POST", "https://bot.example/")))[1])
    monkeypatch.setattr(avisos, "utcnow", lambda: now + timedelta(seconds=10))
    avisos.task_telegram()
    assert not any(ch == "777" for ch, _ in enviados)  # no se le envía una "apertura" nueva
    with session_scope() as s:
        i = s.get(Incident, iid)
        i.recovered_at, i.ended_at = now + timedelta(minutes=1), now + timedelta(minutes=6)
    monkeypatch.setattr(avisos, "utcnow", lambda: now + timedelta(minutes=7))
    avisos.task_telegram()
    assert any(ch == "777" and "recuperación confirmada" in t for ch, t in enviados)


def test_parar_borra_suscripciones(c, bot):
    comando("555", f"/start v_{token_de(crear_vinculo(c, ['bancoestado']).json()['url'])}")
    comando("555", "/parar")
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(TelegramFollow).where(TelegramFollow.chat_id == "555")) == 0


# ------------------------------------------------------------------ widgets
@pytest.mark.parametrize("v", ["compacto", "tarjeta"])
@pytest.mark.parametrize("tema", ["auto", "claro", "oscuro"])
def test_widget_variantes_y_temas(c, v, tema):
    poner_estado("transbank", "operativo")
    r = c.get(f"/embed/transbank?v={v}&tema={tema}")
    assert r.status_code == 200 and f"w--{v}" in r.text and f"w--{tema}" in r.text
    assert "Sin incidentes confirmados" in r.text and "/s/transbank" in r.text and 'target="_blank"' in r.text


def test_widget_cabeceras_seguras_solo_en_embed(c):
    r = c.get("/embed/transbank")
    csp = r.headers["content-security-policy"]
    assert "frame-ancestors *" in csp and "script-src" not in csp and "default-src 'none'" in csp
    assert "x-frame-options" not in r.headers and r.headers["cache-control"].startswith("public")
    assert "<script" not in r.text
    otra = c.get("/s/transbank")
    assert otra.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in otra.headers["content-security-policy"]


def test_widget_parcial_no_dice_caida(c):
    poner_estado("transbank", "problemas")
    r = c.get("/embed/transbank?v=tarjeta").text
    assert "Problemas parciales" in r and "Incidente confirmado" not in r


def test_widget_sin_datos_y_errores(c):
    poner_estado("transbank", "desconocido", medido=False)
    assert "Sin datos suficientes" in c.get("/embed/transbank").text
    assert c.get("/embed/no-existe").status_code == 404
    for malo in ("/embed/transbank?v=gigante", "/embed/transbank?tema=<script>", "/embed/TRANS..bank"):
        r = c.get(malo)
        assert r.status_code in (400, 404) and "<script>" not in r.text


def test_widget_usa_cache_y_cuenta_sitios(c):
    poner_estado("transbank", "operativo")
    c.get("/embed/transbank", headers={"Referer": "https://tienda.ejemplo.cl/pagar?pedido=123"})
    poner_estado("transbank", "caido")
    assert "Sin incidentes confirmados" in c.get("/embed/transbank").text  # caché de 30 s
    with session_scope() as s:
        analitica.volcar(s, forzar=True)
        hosts = {e.clave for e in s.scalars(select(EventoDiario).where(EventoDiario.evento == "embed_vista"))}
    assert "tienda.ejemplo.cl" in hosts and not any("pedido" in h for h in hosts)  # solo el host


def test_generador_de_widgets(c):
    html = c.get("/widgets").text
    assert "data-generador" in html and "/embed/transbank" in html and "Copiar código" in html
    assert "onsubmit" not in html  # sin JavaScript en línea (CSP)


# ------------------------------------------------------------------ API pública v1
def test_api_antigua_sigue_igual(c):
    assert c.get("/api/estado").status_code == 200
    d = c.get("/api/servicios/bancoestado").json()
    assert {"slug", "nombre", "estado", "estado_texto", "motivos"} <= set(d)


def test_v1_lista_paginada_y_filtros(c):
    r = c.get("/api/v1/servicios", params={"pais": "CL", "por_pagina": 5}).json()
    assert len(r["servicios"]) == 5 and r["pagina"] == 1 and r["siguiente"] == 2 and r["total"] > 5
    assert all(s["pais"] == "CL" for s in r["servicios"])
    for malo in ({"pais": "XX"}, {"por_pagina": 500}, {"pagina": 0}, {"estado": "roto"}, {"categoria": "Nada"}):
        e = c.get("/api/v1/servicios", params=malo)
        assert e.status_code == 422 and e.json()["error"]["codigo"] == "parametro"


def test_v1_detalle_incidentes_y_errores(c):
    poner_estado("bancoestado", "caido")
    with session_scope() as s:
        s.add(Incident(service_id=sid("bancoestado"), started_at=utcnow(), peak_state="caido", summary="Caída de prueba",
                       alert_ready_at=utcnow()))
    d = c.get("/api/v1/servicios/bancoestado")
    assert d.status_code == 200 and d.headers["access-control-allow-origin"] == "*"
    assert d.headers["cache-control"] == "public, max-age=30" and d.json()["incidente"]["confirmado"] is True
    inc = c.get("/api/v1/servicios/bancoestado/incidentes").json()
    assert inc["total"] == 1 and inc["incidentes"][0]["en_curso"] is True and inc["incidentes"][0]["url"].endswith(
        f"/incidentes/{inc['incidentes'][0]['id']}")
    e = c.get("/api/v1/servicios/no-existe")
    assert e.status_code == 404 and e.json() == {"error": {"codigo": "no_encontrado", "mensaje": "Servicio no encontrado."}}


def test_v1_limite_de_solicitudes(c):
    codigos = [c.get("/api/v1/servicios/bancoestado").status_code for _ in range(limites.API.por_minuto + 5)]
    assert codigos.count(200) == limites.API.por_minuto and codigos[-1] == 429
    r = c.get("/api/v1/servicios/bancoestado")
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


def test_v1_alto_volumen_no_consulta_la_base_cada_vez(c, monkeypatch):
    """Con caché, 50 solicitudes al mismo servicio calculan el estado una sola vez."""
    llamadas = []
    original = publico.resumen
    monkeypatch.setattr(publico, "resumen", lambda *a, **k: (llamadas.append(1), original(*a, **k))[1])
    for _ in range(50):
        assert c.get("/api/v1/servicios/khipu").status_code == 200
    assert len(llamadas) == 1


def test_v1_no_dispara_mediciones_ni_incidentes(c):
    with session_scope() as s:
        antes = (s.scalar(select(func.count()).select_from(Check)), s.scalar(select(func.count()).select_from(Incident)))
    for ruta in ("/api/v1/servicios", "/api/v1/servicios/khipu", "/embed/khipu", "/api/v1/radar?servicios=khipu"):
        c.get(ruta)
    with session_scope() as s:
        assert (s.scalar(select(func.count()).select_from(Check)), s.scalar(select(func.count()).select_from(Incident))) == antes


def test_documentacion_para_desarrolladores(c):
    html = c.get("/desarrolladores").text
    for texto in ("/api/v1/servicios", "curl", "fetch(", "httpx", "429", "Retry-After", "/widgets"):
        assert texto in html
    assert "/api/v1/servicios/{slug}" in c.get("/api/openapi.json").text


# ------------------------------------------------------------------ analítica anónima
def test_eventos_lista_blanca_y_origen(c):
    ok = c.post("/api/eventos", json={"evento": "favorito_agregado", "clave": "bancoestado"}, headers=ORIGEN)
    assert ok.status_code == 204
    for malo in ({"evento": "inventado"}, {"evento": "favorito_agregado", "clave": "no-existe"},
                 {"evento": "widget_copiado", "clave": "<b>"}):
        assert c.post("/api/eventos", json=malo, headers=ORIGEN).status_code == 422
    assert c.post("/api/eventos", json={"evento": "radar_visto"}, headers={"Origin": "https://otro.example"}).status_code == 403
    with session_scope() as s:
        analitica.volcar(s, forzar=True)
        fila = s.scalar(select(EventoDiario).where(EventoDiario.evento == "favorito_agregado"))
        assert fila.clave == "bancoestado" and fila.n == 1
        columnas = set(EventoDiario.__table__.columns.keys())
    assert columnas == {"dia", "evento", "clave", "n"}  # sin IP ni identificadores


def test_eventos_limite(c):
    codigos = [c.post("/api/eventos", json={"evento": "radar_visto"}, headers=ORIGEN).status_code for _ in range(40)]
    assert codigos.count(204) == 40  # al pasarse se ignoran en silencio (204), sin contar
    with session_scope() as s:
        analitica.volcar(s, forzar=True)
        assert s.scalar(select(EventoDiario.n).where(EventoDiario.evento == "radar_visto")) == limites.EVENTOS.por_minuto


# ------------------------------------------------------------------ SEO y compartir
def test_api_publica_se_puede_apagar_sin_romper_mi_radar(c, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "public_api_enabled", False)
    for ruta in ("/api/v1/servicios", "/api/v1/radar?servicios=khipu", "/desarrolladores",
                 "/api/docs", "/api/openapi.json"):
        assert c.get(ruta).status_code == 404, ruta
    assert "/desarrolladores" not in c.get("/").text
    assert "/desarrolladores" not in c.get("/sitemap.xml").text
    r = c.get("/api/radar", params={"servicios": "khipu"}, headers={"X-Isdown-Internal": "1"})
    assert r.status_code == 200 and r.json()["servicios"][0]["slug"] == "khipu"
    assert c.get("/api/radar", params={"servicios": "khipu"}).status_code == 403


def test_sitemap_canonical_y_robots(c):
    mapa = c.get("/sitemap.xml").text
    assert "/widgets" in mapa and "/desarrolladores" in mapa and "/mi-radar" not in mapa
    ficha = c.get("/s/bancoestado").text
    assert '<link rel="canonical" href="http://testserver/s/bancoestado">' in ficha
    assert 'property="og:image"' in ficha
    assert "canonical" not in c.get("/mi-radar").text
