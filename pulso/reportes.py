"""Opciones de reporte según el servicio.

Cada categoría tiene sus propias opciones ("No puedo transferir" en un banco, "No reproduce videos"
en streaming) y algunos servicios conocidos tienen las suyas (Instagram: historias, reels, mensajes).
"Otro problema" siempre está y permite escribir un texto corto que solo ve el panel de
administración (nunca se publica).
"""
from __future__ import annotations

import re
import unicodedata

ETIQUETAS = {
    "no_carga": "No carga / no abre",
    "login": "No puedo iniciar sesión",
    "app": "Falla la app del celular",
    "lento": "Muy lento",
    "pagos": "Fallan los pagos",
    "abrir_pasarela": "No abre la pasarela al pagar",
    "error_al_pagar": "El pago da error o se rechaza",
    "sin_confirmacion": "El pago quedó sin confirmación",
    "transferencias": "No puedo transferir",
    "tarjeta": "No pasa la tarjeta",
    "mensajes": "No envía o no llegan mensajes",
    "llamadas": "Fallan las llamadas",
    "sin_internet": "Sin internet",
    "datos_moviles": "Sin datos móviles",
    "sin_senal": "Sin señal",
    "reproduccion": "No reproduce videos o música",
    "feed": "No carga el inicio",
    "historias": "No cargan las historias",
    "reels": "No cargan los reels",
    "subir": "No puedo subir fotos o videos",
    "tramites": "No puedo hacer trámites",
    "certificados": "No puedo descargar certificados",
    "clave_unica": "Falla ClaveÚnica",
    "correo": "No llegan o no salen correos",
    "archivos": "No abren o no sincronizan archivos",
    "reuniones": "No puedo unirme a reuniones",
    "respuestas": "No responde o da error",
    "api": "Falla la API",
    "panel": "No carga el panel",
    "pedidos": "No puedo comprar o pedir",
    "seguimiento": "No funciona el seguimiento",
    "partidas": "No puedo conectarme a partidas",
    "sin_servicio": "Sin servicio en mi casa",
    "boletas": "No puedo ver o pagar boletas",
    "horas": "No puedo pedir horas",
    "reservas": "No puedo reservar o comprar pasajes",
    "tarjeta_transporte": "Falla la tarjeta o el pago del pasaje",
    "otro": "Otro problema",
}

POR_CATEGORIA = {
    "Infraestructura": ["no_carga", "panel", "api", "lento"],
    "Mensajería y redes": ["no_carga", "login", "mensajes", "subir", "app"],
    "Correo y trabajo": ["no_carga", "login", "correo", "archivos", "reuniones"],
    "Inteligencia artificial": ["no_carga", "login", "respuestas", "api", "lento"],
    "Bancos": ["no_carga", "login", "transferencias", "tarjeta", "app"],
    "Pagos": ["no_carga", "pagos", "tarjeta", "transferencias", "app"],
    "Gobierno": ["no_carga", "clave_unica", "tramites", "certificados", "lento"],
    "Justicia": ["no_carga", "login", "tramites", "certificados", "lento"],
    "Municipios": ["no_carga", "tramites", "pagos", "certificados", "lento"],
    "Telecomunicaciones": ["sin_internet", "datos_moviles", "sin_senal", "llamadas", "app"],
    "Servicios básicos": ["sin_servicio", "no_carga", "boletas", "app", "lento"],
    "Salud y previsión": ["no_carga", "login", "horas", "certificados", "tramites"],
    "Compras": ["no_carga", "login", "pedidos", "pagos", "app"],
    "Transporte": ["no_carga", "app", "tarjeta_transporte", "seguimiento", "lento"],
    "Envíos": ["no_carga", "seguimiento", "pedidos", "app", "lento"],
    "Entretenimiento": ["no_carga", "login", "reproduccion", "app", "lento"],
    "Juegos": ["no_carga", "login", "partidas", "pedidos", "lento"],
    "Noticias": ["no_carga", "reproduccion", "app", "lento"],
    "Educación": ["no_carga", "login", "tramites", "app", "lento"],
    "Viajes": ["no_carga", "login", "reservas", "pagos", "app"],
}

POR_SERVICIO = {
    "transbank": ["abrir_pasarela", "error_al_pagar", "sin_confirmacion", "no_carga"],
    "mercado-pago": ["abrir_pasarela", "error_al_pagar", "sin_confirmacion", "no_carga"],
    "khipu": ["abrir_pasarela", "error_al_pagar", "sin_confirmacion", "no_carga"],
    "instagram": ["feed", "historias", "reels", "mensajes", "subir", "login"],
    "facebook": ["feed", "mensajes", "subir", "login", "app"],
    "tiktok": ["feed", "reproduccion", "subir", "login", "app"],
    "whatsapp": ["mensajes", "llamadas", "subir", "login", "app"],
    "telegram": ["mensajes", "llamadas", "subir", "app"],
    "x": ["feed", "subir", "mensajes", "login", "app"],
    "youtube": ["reproduccion", "feed", "subir", "login", "app"],
    "netflix": ["reproduccion", "login", "app", "lento"],
    "spotify": ["reproduccion", "login", "app"],
    "discord": ["mensajes", "llamadas", "login", "app"],
    "claveunica": ["login", "no_carga", "lento"],
    "sii": ["no_carga", "clave_unica", "tramites", "certificados", "boletas"],
}


def acepta(slug: str, categoria: str, tipo: str) -> bool:
    if tipo in opciones(slug, categoria):
        return True
    # Todavía pueden llegar reportes del formulario genérico que estuvo publicado para estas pasarelas.
    return slug in {"transbank", "mercado-pago", "khipu"} and tipo in POR_CATEGORIA.get(categoria, ())


def opciones(slug: str, categoria: str) -> list[str]:
    """Claves de reporte para un servicio, siempre terminando en "otro"."""
    keys = POR_SERVICIO.get(slug) or POR_CATEGORIA.get(categoria) or ["no_carga", "login", "pagos", "app", "lento"]
    return [k for k in keys if k != "otro"][:6] + ["otro"]


def etiquetas(slug: str, categoria: str) -> dict[str, str]:
    return {k: ETIQUETAS[k] for k in opciones(slug, categoria)}


def etiqueta(kind: str) -> str:
    return ETIQUETAS.get(kind, kind)


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_URL = re.compile(r"(https?://|www\.)\S+", re.I)
_NUM = re.compile(r"(?:\+?\d[\d .-]{6,}\d)")  # teléfonos, RUT, números de cuenta o tarjeta


def limpiar_texto(texto: str, maximo: int = 200) -> str | None:
    """Texto libre de "Otro": sin caracteres de control y con datos personales ocultos."""
    t = "".join(c for c in (texto or "") if unicodedata.category(c)[0] != "C" or c == " ")
    t = " ".join(t.split())
    t = _EMAIL.sub("[correo oculto]", t)
    t = _URL.sub("[enlace oculto]", t)
    t = _NUM.sub("[número oculto]", t)
    return t[:maximo] or None
