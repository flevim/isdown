from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    """SQLite devuelve fechas sin zona horaria: se asumen UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


_engine: Engine | None = None
_Session: sessionmaker | None = None


def init_engine(url: str | None = None) -> Engine:
    global _engine, _Session
    url = url or get_settings().database_url
    kw: dict = {}
    if url.startswith("sqlite"):
        kw["connect_args"] = {"check_same_thread": False}
    else:
        kw.update(pool_pre_ping=True, pool_size=10, max_overflow=10)
        # Red de seguridad (incidente del 23-11-2026: una transacción quedó abierta 15 h y la web se
        # congeló): una espera de candado se corta a los 10 s, una transacción abandonada se cierra al
        # minuto y ninguna consulta puede durar más de 2 min.
        kw["connect_args"] = {"options": "-c lock_timeout=10000 -c idle_in_transaction_session_timeout=60000 "
                                         "-c statement_timeout=120000"}
    _engine = create_engine(url, **kw)
    _Session = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        init_engine()
    assert _engine is not None
    return _engine


def create_all() -> None:
    from . import models  # noqa: F401

    with get_engine().begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(7943280)"))
        Base.metadata.create_all(conn)
    ensure_columns()


def ensure_columns() -> list[str]:
    """Migración liviana: agrega columnas nuevas (siempre opcionales) a tablas que ya existen.

    Solo agrega, nunca borra ni cambia tipos. Para cambios mayores, usar Alembic (pendiente).
    """
    from sqlalchemy import inspect

    eng = get_engine()
    insp = inspect(eng)
    added = []
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            ddl_type = col.type.compile(dialect=eng.dialect)
            try:  # otro proceso (web/programador) puede haberla agregado al mismo tiempo
                with eng.begin() as conn:
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl_type}'))
                added.append(f"{table.name}.{col.name}")
            except Exception:  # noqa: BLE001
                pass
    return added


@contextmanager
def session_scope() -> Iterator[Session]:
    if _Session is None:
        init_engine()
    assert _Session is not None
    s = _Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    with session_scope() as s:
        yield s
