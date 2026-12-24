"""Límites de uso y caché en memoria para las rutas públicas de crecimiento (API v1, widgets, eventos).

Funciona en producción porque la web corre en UN proceso uvicorn (ver Dockerfile). Si algún día se
usan varios procesos, cada uno tendrá su propio contador (el límite efectivo se multiplica): habría que
moverlo a PostgreSQL o al proxy. No se agrega Redis: no existe en el stack y no hace falta hoy.

La identidad para limitar es un hash de la IP con sal diaria: la IP no se guarda.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

from .config import get_settings

_lock = threading.Lock()


class Limitador:
    """Ventana fija por minuto: `por_minuto` solicitudes por cliente. Memoria acotada (LRU)."""

    def __init__(self, por_minuto: int, max_clientes: int = 20_000):
        self.por_minuto, self.max_clientes = por_minuto, max_clientes
        self._datos: OrderedDict[str, tuple[int, int]] = OrderedDict()

    def permitir(self, cliente: str, ahora: float | None = None) -> tuple[bool, int, int]:
        """(permitido, restantes, segundos_para_reintentar)."""
        ahora = time.time() if ahora is None else ahora
        ventana = int(ahora // 60)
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
        return n <= self.por_minuto, restantes, 60 - int(ahora % 60)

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


def cliente(ip: str | None) -> str:
    dia = time.strftime("%Y-%m-%d", time.gmtime())
    return hashlib.sha256(f"{get_settings().report_ip_salt}|limite|{dia}|{ip or '?'}".encode()).hexdigest()[:24]


API = Limitador(por_minuto=60)        # API v1 pública
EMBED = Limitador(por_minuto=120)     # widgets (cada visitante del sitio externo carga uno)
EVENTOS = Limitador(por_minuto=30)    # analítica anónima
RUM = Limitador(por_minuto=120)       # muestras de experiencia real (el navegador ya muestrea)
VINCULOS = Limitador(por_minuto=5)    # enlaces de Telegram
CACHE = Cache(ttl=30)                 # respuestas públicas ya calculadas
