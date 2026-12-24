"""Modelo de datos de Pulso."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, utcnow

TZ = DateTime(timezone=True)

STATES = ("operativo", "degradado", "problemas", "caido", "mantenimiento", "desconocido")


class Service(Base):
    """Un sitio, app o proveedor vigilado. Se carga desde catalog/servicios.toml."""
    __tablename__ = "services"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(60))
    country: Mapped[str] = mapped_column(String(10), default="global")
    url: Mapped[str] = mapped_column(String(300))  # lo que revisan las sondas
    is_provider: Mapped[bool] = mapped_column(Boolean, default=False)
    statuspage: Mapped[str | None] = mapped_column(String(300), nullable=True)  # tipo:url
    provider_key: Mapped[str | None] = mapped_column(String(40), nullable=True)  # p. ej. "cloudflare"
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    asns: Mapped[list | None] = mapped_column(JSON, nullable=True)  # redes de acceso de un operador (para señales externas)
    # Contenido esperado de la página final (debe_contener, no_debe_contener, mantenimiento,
    # hosts_finales, min_bytes). Vacío = solo se comprueba el código HTTP.
    contenido: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # "http" (por omisión) o "browser" para páginas que necesitan JavaScript. El navegador es
    # honesto: no resuelve retos, no usa stealth y no inicia sesión.
    render: Mapped[str] = mapped_column(String(10), default="http")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    edited_by_admin: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    state: Mapped["ServiceState | None"] = relationship(uselist=False, back_populates="service")


class Region(Base):
    """Una sonda en un lugar del mundo (se registra sola al enviar resultados)."""
    __tablename__ = "regions"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    country: Mapped[str] = mapped_column(String(10), default="")


class Check(Base):
    """Resultado de una revisión (se conservan 48 h; luego quedan los agregados)."""
    __tablename__ = "checks"
    __table_args__ = (Index("ix_checks_service_ts", "service_id", "ts"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"))
    region: Mapped[str] = mapped_column(String(40))
    ts: Mapped[datetime] = mapped_column(TZ, default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(20))  # ok|bloqueado|http_4xx|http_5xx|dns|timeout|conexion|tls|contenido|mantenimiento|otro
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str] = mapped_column(String(200), default="")


class Aggregate5m(Base):
    """Disponibilidad y latencia por servicio, región y bloque de 5 minutos (90 días)."""
    __tablename__ = "aggregates_5m"
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    region: Mapped[str] = mapped_column(String(40), primary_key=True)
    bucket: Mapped[datetime] = mapped_column(TZ, primary_key=True)
    checks: Mapped[int] = mapped_column(Integer, default=0)
    fails: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)


class OfficialStatus(Base):
    """Lo que dice la página de estado oficial del servicio."""
    __tablename__ = "official_status"
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    indicator: Mapped[str] = mapped_column(String(20), default="none")  # none|minor|major|critical|maintenance
    description: Mapped[str] = mapped_column(String(300), default="")
    incidents: Mapped[list] = mapped_column(JSON, default=list)  # [{titulo, estado, url, desde}]
    fetched_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    error: Mapped[str] = mapped_column(String(300), default="")


class PaymentStatus(Base):
    """Última lectura válida de la fuente oficial de una pasarela de pago."""
    __tablename__ = "payment_status"
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    fetched_at: Mapped[datetime] = mapped_column(TZ)
    components: Mapped[dict] = mapped_column(JSON)
    active: Mapped[list] = mapped_column(JSON)
    recent: Mapped[list] = mapped_column(JSON)


class PilotStore(Base):
    """Tienda inscrita voluntariamente para compartir conteos de Webpay Plus."""
    __tablename__ = "pilot_stores"
    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    integration: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class PilotPaymentWindow(Base):
    __tablename__ = "pilot_payment_windows"
    __table_args__ = (Index("ix_pilot_payment_window_start", "started_at"),)
    store_slug: Mapped[str] = mapped_column(ForeignKey("pilot_stores.slug", ondelete="CASCADE"), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(TZ, primary_key=True)
    stage: Mapped[str] = mapped_column(String(20), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer)
    technical_errors: Mapped[int] = mapped_column(Integer)
    declined: Mapped[int] = mapped_column(Integer)
    pending: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)


class PaymentNoticeObservation(Base):
    __tablename__ = "payment_notice_observations"
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    published_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(TZ)
    title: Mapped[str] = mapped_column(String(240))
    url: Mapped[str] = mapped_column(String(300))


class PilotPaymentSignal(Base):
    __tablename__ = "pilot_payment_signals"
    ended_at: Mapped[datetime] = mapped_column(TZ, primary_key=True)
    stage: Mapped[str] = mapped_column(String(20), primary_key=True)
    detected_at: Mapped[datetime] = mapped_column(TZ)
    diagnosis: Mapped[str] = mapped_column(String(120))
    stores: Mapped[int] = mapped_column(Integer)


class Dependency(Base):
    """De qué proveedor depende un servicio (DNS, CDN, alojamiento)."""
    __tablename__ = "dependencies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # dns|cdn|hosting
    provider_key: Mapped[str] = mapped_column(String(40))  # cloudflare, aws, ...
    detail: Mapped[str] = mapped_column(String(300), default="")
    updated_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)


class ServiceState(Base):
    """Estado actual calculado de cada servicio."""
    __tablename__ = "service_states"
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    state: Mapped[str] = mapped_column(String(20), default="desconocido")
    reasons: Mapped[list] = mapped_column(JSON, default=list)  # textos en español
    regions: Mapped[dict] = mapped_column(JSON, default=dict)  # {region: {estado, latencia, detalle}}
    cause_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reports_recent: Mapped[int] = mapped_column(Integer, default=0)
    since: Mapped[datetime] = mapped_column(TZ, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)
    healthy_since: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    service: Mapped[Service] = relationship(back_populates="state")


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (Index("ix_incidents_open", "service_id", "ended_at"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(TZ, default=utcnow, index=True)
    ended_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    recovered_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    scope: Mapped[str | None] = mapped_column(String(16), nullable=True)  # pagos | sitio (NULL)
    alert_ready_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    alert_checked_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    alert_source: Mapped[str | None] = mapped_column(String(16), nullable=True)  # oficial | sondas
    peak_state: Mapped[str] = mapped_column(String(20))
    cause_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    timeline: Mapped[list] = mapped_column(JSON, default=list)  # [{ts, estado, texto}]
    service: Mapped[Service] = relationship()


class TelegramFollow(Base):
    __tablename__ = "telegram_follows"
    __table_args__ = (Index("ix_telegram_follow_service", "service_id"),)
    chat_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)


class TelegramDelivery(Base):
    __tablename__ = "telegram_deliveries"
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    opened_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)


class OperatorNotice(Base):
    """Aviso al operador por una caída visible que aún no cumple la regla de alertas públicas."""
    __tablename__ = "operator_notices"
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True)
    opened_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)


class OperatorPaymentNotice(Base):
    """Aviso al operador por un problema de pagos que informa el proveedor (parcial o degradado)."""
    __tablename__ = "operator_payment_notices"
    slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    clave: Mapped[str] = mapped_column(String(160), primary_key=True)  # aviso:<id> o funcion:<nombre>
    texto: Mapped[str] = mapped_column(String(300), default="")
    opened_at: Mapped[datetime] = mapped_column(TZ)
    closed_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)


class Correction(Base):
    __tablename__ = "corrections"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service_id: Mapped[int | None] = mapped_column(ForeignKey("services.id", ondelete="SET NULL"), nullable=True)
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True)
    ts: Mapped[datetime] = mapped_column(TZ, default=utcnow, index=True)
    ip_hash: Mapped[str] = mapped_column(String(64), index=True)
    text: Mapped[str] = mapped_column(String(400))


class Report(Base):
    """Reporte anónimo de un usuario ("yo también tengo problemas")."""
    __tablename__ = "reports"
    __table_args__ = (Index("ix_reports_service_ts", "service_id", "ts"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(TZ, default=utcnow)
    kind: Mapped[str] = mapped_column(String(20))
    ip_hash: Mapped[str] = mapped_column(String(64), index=True)  # sha256(sal diaria + IP); no se guarda la IP
    # Ubicación aproximada derivada de la IP en el momento (la IP no se guarda)
    country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    region: Mapped[str | None] = mapped_column(String(80), nullable=True)
    city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    texto: Mapped[str | None] = mapped_column(String(200), nullable=True)  # solo con "Otro"; lo ve solo el panel


class SchedulerRun(Base):
    __tablename__ = "scheduler_runs"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_run_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    last_result: Mapped[dict] = mapped_column(JSON, default=dict)


class ExternalSignal(Base):
    """Caída de internet detectada por una fuente externa (IODA, Cloudflare Radar)."""
    __tablename__ = "external_signals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(30))  # ioda | cloudflare_radar
    external_id: Mapped[str] = mapped_column(String(200), index=True)
    scope: Mapped[str] = mapped_column(String(20))  # pais | region | asn
    code: Mapped[str] = mapped_column(String(40))  # "CL", "7418", id de región
    name: Mapped[str] = mapped_column(String(200), default="")
    country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    started_at: Mapped[datetime] = mapped_column(TZ)
    ended_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    detail: Mapped[str] = mapped_column(String(300), default="")
    url: Mapped[str] = mapped_column(String(300), default="")
    fetched_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)


class ProbeState(Base):
    """Salud de una sonda v2 (latido y última ingesta). Las mediciones van en Check."""
    __tablename__ = "probe_states"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    last_results_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    heartbeat: Mapped[dict] = mapped_column(JSON, default=dict)  # estado, revisados, subsolicitudes, error, colo
    rejected: Mapped[int] = mapped_column(Integer, default=0)    # mediciones rechazadas (acumulado)


class ProbeNonce(Base):
    """Nonces ya usados por una sonda v2 (protección contra replay; se borran a los 15 min)."""
    __tablename__ = "probe_nonces"
    probe: Mapped[str] = mapped_column(String(40), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    ts: Mapped[datetime] = mapped_column(TZ, default=utcnow, index=True)


class ProbeBatch(Base):
    """Lotes de resultados ya recibidos (idempotencia; se borran junto con las revisiones)."""
    __tablename__ = "probe_batches"
    probe: Mapped[str] = mapped_column(String(40), primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(TZ, default=utcnow, index=True)
    saved: Mapped[int] = mapped_column(Integer, default=0)
    rejected: Mapped[int] = mapped_column(Integer, default=0)


class TelegramLink(Base):
    """Vínculo de un solo uso entre la web y el bot: lleva los servicios a seguir. Se guarda solo el
    hash del token; vence en 15 minutos y se borra con la retención."""
    __tablename__ = "telegram_links"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    service_ids: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(TZ, default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(TZ)
    used_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)


class TelegramChat(Base):
    """Preferencias de un chat de Telegram: hoy solo la pausa de avisos (sin datos personales)."""
    __tablename__ = "telegram_chats"
    chat_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    paused_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)


class EventoDiario(Base):
    """Analítica anónima: contadores agregados por día, evento y clave (p. ej. el slug). Sin IP, sin
    identificadores de persona ni de dispositivo."""
    __tablename__ = "eventos_diarios"
    dia: Mapped[str] = mapped_column(String(10), primary_key=True)       # AAAA-MM-DD (hora de Chile)
    evento: Mapped[str] = mapped_column(String(40), primary_key=True)
    clave: Mapped[str] = mapped_column(String(120), primary_key=True, default="")
    n: Mapped[int] = mapped_column(Integer, default=0)


class RumSample(Base):
    """Una muestra anónima de experiencia real de un visitante (RUM).

    No guarda IP, cookies, user-agent, URL completa ni identificadores. Solo ruta, tiempos y
    contadores de errores, con muestreo en el navegador. Se conserva `rum_days` y se agrega al leer.
    """
    __tablename__ = "rum_samples"
    __table_args__ = (Index("ix_rum_site_ts", "site", "ts"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(TZ, default=utcnow, index=True)
    site: Mapped[str] = mapped_column(String(40), default="isdown")
    route: Mapped[str] = mapped_column(String(160), default="/")
    ttfb_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    lcp_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    inp_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    cls: Mapped[float | None] = mapped_column(Float, nullable=True)
    errores: Mapped[int] = mapped_column(Integer, default=0)
    recursos_fallidos: Mapped[int] = mapped_column(Integer, default=0)
    dispositivo: Mapped[str] = mapped_column(String(10), default="otro")
    conexion: Mapped[str] = mapped_column(String(20), default="")


class ProbeBreaker(Base):
    """Circuit breaker de un par (servicio, sonda). Ver pulso/breaker.py."""
    __tablename__ = "probe_breakers"
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    probe: Mapped[str] = mapped_column(String(40), primary_key=True)
    state: Mapped[str] = mapped_column(String(10), default="CLOSED")  # CLOSED | OPEN | HALF_OPEN
    consecutive: Mapped[int] = mapped_column(Integer, default=0)      # restricciones seguidas
    opened_count: Mapped[int] = mapped_column(Integer, default=0)     # veces que se abrió (acumulado)
    failovers: Mapped[int] = mapped_column(Integer, default=0)        # veces que esta sonda midió como respaldo
    next_attempt_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    last_evidence: Mapped[str] = mapped_column(String(24), default="")
    last_seen_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
    last_failover_at: Mapped[datetime | None] = mapped_column(TZ, nullable=True)
