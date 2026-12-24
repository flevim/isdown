"""Protección de /api/* y del bot de Telegram: nadie las usa sin autorización."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pulso import avisos, limites
from pulso.config import get_settings
from pulso.db import session_scope, utcnow
from pulso.models import Incident, Service, TelegramFollow
from pulso.web.app import app


@pytest.fixture(autouse=True)
def reloj_fijo(monkeypatch):
    """Los límites usan ventanas fijas por minuto: sin esto, un cambio de minuto en medio de una prueba la vuelve inestable."""
    for limitador in (limites.SITIO_MIN, limites.SITIO_HORA, limites.TELEGRAM):
        original = limitador.permitir
        monkeypatch.setattr(limitador, "permitir", lambda cliente, ahora=None, _o=original: _o(cliente, 1_800_000_030.0))


@pytest.fixture
def c():
    with TestClient(app) as cliente:
        yield cliente


# ------------------------------------------------------------------ web
def test_rutas_internas_tienen_limite_por_minuto(c):
    codigos = [c.get("/api/servicios/bancoestado").status_code for _ in range(limites.SITIO_MIN.por_minuto + 5)]
    assert codigos.count(200) == limites.SITIO_MIN.por_minuto and codigos[-1] == 429
    r = c.get("/api/estado")  # el límite es por IP, no por ruta
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert r.json()["error"]["codigo"] == "limite"


def test_limite_por_hora_aunque_se_respete_el_de_minuto(c, monkeypatch):
    monkeypatch.setattr(limites.SITIO_HORA, "por_minuto", 3)
    assert [c.get("/api/estado").status_code for _ in range(4)] == [200, 200, 200, 429]
    limites.SITIO_MIN.reiniciar()  # otra ventana de minuto: la hora sigue agotada
    assert c.get("/api/estado").status_code == 429


def test_limite_es_por_cliente(c):
    for _ in range(limites.SITIO_MIN.por_minuto + 1):
        c.get("/api/estado")
    assert c.get("/api/estado").status_code == 429
    assert c.get("/api/estado", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 429  # no se confía en la cabecera
    assert limites.SITIO_MIN.permitir(limites.cliente("198.51.100.7"))[0]


def test_navegador_desde_otro_sitio_es_rechazado(c):
    r = c.get("/api/estado", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and r.json()["error"]["codigo"] == "origen"
    assert c.get("/api/estado", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert c.get("/api/estado").status_code == 200  # curl y el monitor no envían la cabecera
    assert "access-control-allow-origin" not in c.get("/api/estado").headers


def test_no_se_limitan_sondas_monitor_ni_analitica(c):
    for _ in range(limites.SITIO_MIN.por_minuto + 20):
        assert c.get("/api/salud").status_code in (200, 503)
    assert c.get("/api/interno/objetivos").status_code != 429
    assert c.get("/api/estado").status_code == 200  # /api/salud no consumió el límite del sitio


def test_resumen_de_rendimiento_si_se_limita_aunque_la_ingesta_no(c):
    for _ in range(limites.SITIO_MIN.por_minuto):
        c.get("/api/rum/resumen")
    assert c.get("/api/rum/resumen").status_code == 429


def test_ipv6_se_limita_por_bloque_64_y_ipv4_por_direccion():
    a, b = limites.cliente("2001:db8:1:2::1"), limites.cliente("2001:db8:1:2:ffff::9")
    assert a == b  # mismo /64: rotar direcciones no da un contador nuevo
    assert a != limites.cliente("2001:db8:1:3::1")
    assert limites.cliente("198.51.100.7") != limites.cliente("198.51.100.8")
    assert limites.cliente(None) == limites.cliente("?")


def test_api_publica_sigue_apagada_en_produccion(c, monkeypatch):
    monkeypatch.setattr(get_settings(), "public_api_enabled", False)
    for ruta in ("/api/v1/servicios", "/api/v1/servicios/bancoestado", "/api/v1/radar?servicios=khipu",
                 "/desarrolladores", "/api/docs", "/api/openapi.json"):
        assert c.get(ruta).status_code == 404, ruta


# ------------------------------------------------------------------ Telegram
@pytest.fixture
def bot(c, monkeypatch):  # `c` arranca la aplicación y carga el catálogo
    cfg = get_settings()
    monkeypatch.setattr(cfg, "telegram_bot_token", "123:prueba")  # credencial simulada
    monkeypatch.setattr(cfg, "telegram_bot_username", "EjemploPulsoBot")
    monkeypatch.setattr(cfg, "telegram_chat_id", "99")
    monkeypatch.setattr(cfg, "public_alerts", False)
    monkeypatch.setattr(cfg, "telegram_allowed_chats", "")
    return cfg


class _Respuesta:
    def __init__(self, mensajes):
        self._m = mensajes

    def raise_for_status(self):
        pass

    def json(self):
        return {"result": [{"update_id": i + 1, "message": {"chat": {"type": "private", "id": chat}, "text": texto}}
                           for i, (chat, texto) in enumerate(self._m)]}


def leer(monkeypatch, mensajes):
    monkeypatch.setattr(avisos, "_api", lambda metodo, payload: _Respuesta(mensajes))
    with session_scope() as s:
        return avisos._poll(s, utcnow(), "EjemploPulsoBot")


def seguimientos(chat):
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(TelegramFollow).where(TelegramFollow.chat_id == chat))


def servicio_id(slug="bancoestado"):
    with session_scope() as s:
        i = s.scalar(select(Service.id).where(Service.slug == slug))
    assert i, "el catálogo no está cargado: la prueba no probaría nada"
    return i


def test_un_desconocido_no_puede_usar_el_bot_con_alertas_apagadas(bot, monkeypatch):
    i = servicio_id()
    respuestas = leer(monkeypatch, [(555, f"/start follow_{i}"), (555, "/mis_servicios")])
    assert respuestas == {}  # ni siquiera se le responde
    assert seguimientos("555") == 0


def test_el_operador_sigue_siendo_atendido(bot, monkeypatch):
    i = servicio_id()
    respuestas = leer(monkeypatch, [(99, f"/start follow_{i}")])
    assert "Sigues a" in respuestas["99"] and seguimientos("99") == 1


def test_chat_de_la_lista_blanca_es_atendido(bot, monkeypatch):
    monkeypatch.setattr(bot, "telegram_allowed_chats", " 777 , 888 ")
    i = servicio_id()
    respuestas = leer(monkeypatch, [(777, f"/start follow_{i}"), (555, f"/start follow_{i}")])
    assert set(respuestas) == {"777"} and seguimientos("777") == 1 and seguimientos("555") == 0


def test_con_alertas_publicas_encendidas_se_atiende_a_todos(bot, monkeypatch):
    monkeypatch.setattr(bot, "public_alerts", True)
    respuestas = leer(monkeypatch, [(555, f"/start follow_{servicio_id()}")])
    assert "Sigues a" in respuestas["555"]


def test_un_mismo_chat_no_puede_inundar_el_bot(bot, monkeypatch):
    monkeypatch.setattr(bot, "public_alerts", True)
    leer(monkeypatch, [(555, "/mis_servicios")] * (limites.TELEGRAM.por_minuto + 10))
    assert not limites.TELEGRAM.permitir("tg:555")[0]
    assert limites.TELEGRAM.permitir("tg:556")[0]


def test_no_se_entregan_avisos_a_chats_no_autorizados(bot, monkeypatch):
    """Un seguimiento antiguo de un chat que ya no está autorizado no recibe nada."""
    i = servicio_id()
    ahora = utcnow()
    with session_scope() as s:
        s.add(TelegramFollow(chat_id="555", service_id=i, created_at=ahora - timedelta(hours=2)))
        s.add(Incident(service_id=i, started_at=ahora - timedelta(minutes=30), alert_ready_at=ahora - timedelta(minutes=20),
                       alert_checked_at=ahora, summary="prueba", peak_state="caido"))
    enviados = []
    monkeypatch.setattr(avisos, "_send", lambda chat, texto: enviados.append(chat) or 200)
    with session_scope() as s:
        avisos._deliver(s, utcnow(), {}, "EjemploPulsoBot")
    assert "555" not in enviados and "99" in enviados  # solo el operador
