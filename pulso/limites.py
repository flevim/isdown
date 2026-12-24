"""Límites de uso y caché en memoria para las rutas públicas de crecimiento (API v1, widgets, eventos).

Funciona en producción porque la web corre en UN proceso uvicorn (ver Dockerfile). Si algún día se
usan varios procesos, cada uno tendrá su propio contador (el límite efectivo se multiplica): habría que
moverlo a PostgreSQL o al proxy. No se agrega Redis: no existe en el stack y no hace falta hoy.

La identidad para limitar es un hash de la IP con sal diaria: la IP no se guarda.
"""
from __future__ import annotations

import hashlib
import ipaddress
import threading
import time
from collections import OrderedDict

from .config import get_settings

_lock = threading.Lock()


class Limitador:
    """Ventana fija: `por_minuto` solicitudes por cliente en cada ventana (60 s por defecto).
    Memoria acotada (LRU). Con `ventana_s=3600` el mismo límite se mide por hora."""

    def __init__(self, por_minuto: int, max_clientes: int = 20_000, ventana_s: int = 60):
        self.por_minuto, self.max_clientes, self.ventana_s = por_minuto, max_clientes, ventana_s
        self._datos: OrderedDict[str, tuple[int, int]] = OrderedDict()

    def permitir(self, cliente: str, ahora: float | None = None) -> tuple[bool, int, int]:
        """(permitido, restantes, segundos_para_reintentar)."""
        ahora = time.time() if ahora is None else ahora
        ventana = int(ahora // self.ventana_s)
        with _lock:
            v, n = self._datos.get(cliente, (ventana, 0))
            if v != ventana:
                v, n = ventana, 0
            n += 1
            self._datos[cliente] = (v, n)
            self._datos.move_to_end(cliente)
            while len(self._datos) > self.max_clientes:
                self._datos.popitem(last=False)
        restantes = max(0, self.por_minuto - n)
        return n <= self.por_minuto, restantes, self.ventana_s - int(ahora % self.ventana_s)

    def reiniciar(self) -> None:
        with _lock:
            self._datos.clear()


class Cache:
    """Caché de respuestas por clave con vencimiento (segundos). Memoria acotada."""

    def __init__(self, ttl: float, max_items: int = 2_000):
        self.ttl, self.max_items = ttl, max_items
        self._datos: OrderedDict[str, tuple[float, object]] = OrderedDict()

    def obtener(self, clave: str):
        with _lock:
            item = self._datos.get(clave)
            if item and time.monotonic() - item[0] < self.ttl:
                return item[1]
        return None

    def guardar(self, clave: str, valor) -> None:
        with _lock:
            self._datos[clave] = (time.monotonic(), valor)
            self._datos.move_to_end(clave)
            while len(self._datos) > self.max_items:
                self._datos.popitem(last=False)

    def limpiar(self) -> None:
        with _lock:
            self._datos.clear()


def _identidad_de_red(ip: str | None) -> str:
    """IPv4 tal cual; IPv6 por bloque /64 (quien tiene un /64 dispone de 2^64 direcciones y rotaría la clave)."""
    try:
        direccion = ipaddress.ip_address(ip or "")
    except ValueError:
        return ip or "?"
    if direccion.version == 6:
        return str(ipaddress.ip_network(f"{direccion}/64", strict=False))
    return str(direccion)


def cliente(ip: str | None) -> str:
    ip = _identidad_de_red(ip)
    dia = time.strftime("%Y-%m-%d", time.gmtime())
    return hashlib.sha256(f"{get_settings().report_ip_salt}|limite|{dia}|{ip or '?'}".encode()).hexdigest()[:24]


API = Limitador(por_minuto=60)        # API v1 pública
EMBED = Limitador(por_minuto=120)     # widgets (cada visitante del sitio externo carga uno)
EVENTOS = Limitador(por_minuto=30)    # analítica anónima
RUM = Limitador(por_minuto=120)       # muestras de experiencia real (el navegador ya muestrea)
VINCULOS = Limitador(por_minuto=5)    # enlaces de Telegram
# Rutas /api/* que usa el propio sitio (estado, ficha, búsqueda, métricas). Un visitante normal hace
# unas pocas por minuto; esto frena a quien las use como API sin permiso.
SITIO_MIN = Limitador(por_minuto=120, max_clientes=100_000)
SITIO_HORA = Limitador(por_minuto=5000, max_clientes=100_000, ventana_s=3600)  # una pestaña abierta hace ~60 por hora; admite una oficina entera tras una IP
# Comandos al bot de Telegram por chat (una persona no escribe más de 20 por minuto).
TELEGRAM = Limitador(por_minuto=20, max_clientes=5_000)
CACHE = Cache(ttl=30)                 # respuestas públicas ya calculadas
