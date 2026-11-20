"""Buscador predictivo: encuentra servicios aunque el nombre no esté exacto."""
from types import SimpleNamespace as N

import pytest

from pulso import buscar

SVCS = [N(name=n, slug=s, aliases=a, url=u) for n, s, a, u in [
    ("BancoEstado", "bancoestado", ["banco estado", "cuentarut"], "https://www.bancoestado.cl/"),
    ("Banco Central de Chile", "banco-central", [], "https://www.bcentral.cl/"),
    ("WhatsApp", "whatsapp", [], "https://www.whatsapp.com/"),
    ("Mercado Pago", "mercado-pago", [], "https://www.mercadopago.cl/"),
    ("BCI", "bci", [], "https://www.bci.cl/"),
    ("Tribunal Constitucional", "tribunal-constitucional", ["tc"], "https://www.tcchile.cl/"),
    ("Twitch", "twitch", [], "https://www.twitch.tv/"),
    ("ClaveÚnica", "claveunica", [], "https://claveunica.gob.cl/"),
]]


def primero(q):
    r = buscar.buscar(q, SVCS)
    return r[0][1].name if r else None


@pytest.mark.parametrize("q,esperado", [
    ("whatsap", "WhatsApp"),             # incompleto
    ("WHATSAPP", "WhatsApp"),            # mayúsculas
    ("banco est", "BancoEstado"),        # palabras incompletas
    ("bancoetado", "BancoEstado"),       # letra faltante
    ("whatsaap", "WhatsApp"),            # letra de más
    ("mercadopago", "Mercado Pago"),     # sin espacio
    ("clave unica", "ClaveÚnica"),       # sin acento y con espacio
    ("bci.cl", "BCI"),                   # por dirección web
    ("cuentarut", "BancoEstado"),        # por alias
    ("tc", "Tribunal Constitucional"),   # alias corto
])
def test_encuentra_aunque_no_sea_exacto(q, esperado):
    assert primero(q) == esperado


def test_consulta_corta_no_trae_ruido():
    assert [s.name for _, s in buscar.buscar("tc", SVCS)] == ["Tribunal Constitucional"]


def test_sin_parecido_no_devuelve_nada():
    assert buscar.buscar("xyzzz", SVCS) == []


def test_exactos_no_se_mezclan_con_parecidos():
    nombres = [s.name for _, s in buscar.buscar("banco", SVCS)]
    assert set(nombres) == {"BancoEstado", "Banco Central de Chile"}
