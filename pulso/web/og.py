"""Imagen para compartir (Open Graph, 1200×630) con el estado de un servicio.

Es lo que muestran WhatsApp, X, Telegram o Facebook al pegar el enlace de una página de isdown:
"BancoEstado: caído desde las 15:47". Se genera con Pillow y la fuente del sitio, y se guarda en
memoria unos minutos para no dibujarla en cada visita.
"""
from __future__ import annotations

import io
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

FUENTE = Path(__file__).parent / "static" / "fuentes" / "chivo-mono-variable.woff2"
ANCHO, ALTO = 1200, 630
TINTA, PAPEL, GRIS = (27, 31, 42), (238, 240, 244), (91, 97, 112)
COLOR = {"caido": (207, 58, 44), "problemas": (232, 185, 58), "degradado": (232, 185, 58),
         "mantenimiento": (120, 140, 200), "operativo": (111, 211, 143), "desconocido": (160, 166, 178)}
CHILE = ZoneInfo("America/Santiago")
_cache: dict[tuple, tuple[float, bytes]] = {}
TTL = 120  # segundos


def _fuente(tam: int, peso: str = "Bold") -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(FUENTE), tam)
    try:
        f.set_variation_by_name(peso)
    except (OSError, ValueError):
        pass
    return f


def _ajustar(draw: ImageDraw.ImageDraw, texto: str, ancho: int, tam: int, minimo: int = 40) -> ImageFont.FreeTypeFont:
    """La fuente más grande con la que el texto cabe en el ancho (los nombres largos se achican)."""
    while tam > minimo:
        f = _fuente(tam, "ExtraBold")
        if draw.textlength(texto, font=f) <= ancho:
            return f
        tam -= 4
    return _fuente(minimo, "ExtraBold")


def _logo(draw: ImageDraw.ImageDraw, x: int, y: int, escala: float, color) -> None:
    pts = [(2, 18), (22, 18), (29, 6), (38, 32), (45, 18), (55, 18), (62, 40)]
    draw.line([(x + px * escala, y + py * escala) for px, py in pts], fill=color, width=max(3, int(5 * escala)),
              joint="curve")


def _lineas(draw, texto: str, ancho: int, tam: int = 96, minimo: int = 44, max_lineas: int = 3,
            alto: int = 170):
    """Parte el nombre en hasta tres líneas con la fuente más grande posible."""
    while True:
        f = _fuente(tam, "ExtraBold")
        lineas, actual = [], ""
        for w in texto.split():
            prueba = (actual + " " + w).strip()
            if draw.textlength(prueba, font=f) <= ancho or not actual:
                actual = prueba
            else:
                lineas.append(actual)
                actual = w
        lineas.append(actual)
        cabe = (len(lineas) <= max_lineas and len(lineas) * tam * 1.12 <= alto
                and all(draw.textlength(x, font=f) <= ancho for x in lineas))
        if cabe or tam <= minimo:
            if len(lineas) > max_lineas:  # lo que no cabe se junta en la última línea y se corta con «…»
                lineas = lineas[:max_lineas - 1] + [" ".join(lineas[max_lineas - 1:])]
            lineas[-1] = _cortar(draw, lineas[-1], f, ancho)
            return f, lineas
        tam -= 4


def _cortar(draw, texto: str, font, ancho: int) -> str:
    if draw.textlength(texto, font=font) <= ancho:
        return texto
    while texto and draw.textlength(texto + "…", font=font) > ancho:
        texto = texto[:-1]
    return texto.rstrip() + "…"


def imagen(nombre: str, estado: str, etiqueta: str, desde: datetime | None, reportes: int, dominio: str) -> bytes:
    clave = (nombre, estado, desde.isoformat() if desde else "", reportes // 10, dominio)
    hit = _cache.get(clave)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]

    img = Image.new("RGB", (ANCHO, ALTO), PAPEL)
    d = ImageDraw.Draw(img)
    color = COLOR.get(estado, COLOR["desconocido"])

    # Bloque de tinta a la izquierda: el logo y el estado en su color.
    d.rectangle([0, 0, 380, ALTO], fill=TINTA)
    _logo(d, 60, 70, 3.6, COLOR["caido"])
    f_estado = _ajustar(d, etiqueta, 280, 64, 36)
    d.rectangle([60, 330, 92, 362], fill=color)
    d.text((60, 380), etiqueta, font=f_estado, fill=color)
    d.text((60, ALTO - 90), "isdown", font=_fuente(44, "ExtraBold"), fill=PAPEL)

    # Texto a la derecha.
    x, ancho = 440, ANCHO - 440 - 60
    d.text((x, 80), "¿Está caído?", font=_fuente(40, "Medium"), fill=GRIS)
    f_nombre, lineas = _lineas(d, nombre, ancho)
    y = 140
    for ln in lineas:
        d.text((x, y), ln, font=f_nombre, fill=TINTA)
        y += int(f_nombre.size * 1.12)

    linea = etiqueta
    if desde:
        linea += " desde las " + desde.astimezone(CHILE).strftime("%H:%M")
    y = 330
    f_linea = _ajustar(d, linea, ancho, 44, 30)
    d.text((x, y), linea, font=f_linea, fill=TINTA)
    if reportes:
        d.text((x, y + 70), f"{reportes} reporte{'s' if reportes != 1 else ''} en la última hora",
               font=_fuente(36, "Medium"), fill=GRIS)
    ahora = datetime.now(CHILE).strftime("%H:%M")
    d.text((x, ALTO - 90), f"{dominio} · {ahora} hora de Chile", font=_fuente(30, "Medium"), fill=GRIS)

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    data = buf.getvalue()
    if len(_cache) > 300:
        _cache.clear()
    _cache[clave] = (time.time(), data)
    return data
