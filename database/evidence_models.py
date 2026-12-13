"""Persistent, append-only *observation audit* events (not model weights).

No UPDATE/DELETE endpoint is provided. Production retention, access control,
DB-level immutability and write identities must be implemented by Core.
"""
from datetime import datetime

from sqlalchemy import DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class ComponentEvidenceRecord(Base):
    __tablename__ = "component_evidence_events"

    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    component: Mapped[str] = mapped_column(String(16), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    zone_id: Mapped[str] = mapped_column(String(128), nullable=False)
    device_id: Mapped[str | None] = mapped_column(String(128))
    packet_id: Mapped[str | None] = mapped_column(String(128))
    observation_id: Mapped[str | None] = mapped_column(String(128))
    correlation_id: Mapped[str | None] = mapped_column(String(128))
    source_origin: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_component_events_component_time", "component", "occurred_at"),
        Index("ix_component_events_zone_time", "zone_id", "occurred_at"),
        Index("ix_component_events_packet", "packet_id"),
        Index("ix_component_events_observation", "observation_id"),
    )
