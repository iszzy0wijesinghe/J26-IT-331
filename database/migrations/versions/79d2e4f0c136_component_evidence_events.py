"""Append-only component evidence for Admin views.

Revision ID: 79d2e4f0c136
Revises: 70edc0f1d309
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "79d2e4f0c136"
down_revision = "70edc0f1d309"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "component_evidence_events",
        sa.Column("event_id", sa.String(128), primary_key=True),
        sa.Column("schema_version", sa.String(32), nullable=False),
        sa.Column("component", sa.String(16), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("zone_id", sa.String(128), nullable=False),
        sa.Column("device_id", sa.String(128)),
        sa.Column("packet_id", sa.String(128)),
        sa.Column("observation_id", sa.String(128)),
        sa.Column("correlation_id", sa.String(128)),
        sa.Column("source_origin", sa.String(32), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("stored_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("component IN ('C1','C2','C4','GOLDEN')", name="ck_evidence_component"),
    )
    op.create_index("ix_component_events_component_time", "component_evidence_events", ["component", "occurred_at"])
    op.create_index("ix_component_events_zone_time", "component_evidence_events", ["zone_id", "occurred_at"])
    op.create_index("ix_component_events_packet", "component_evidence_events", ["packet_id"])
    op.create_index("ix_component_events_observation", "component_evidence_events", ["observation_id"])


def downgrade() -> None:
    op.drop_index("ix_component_events_observation", table_name="component_evidence_events")
    op.drop_index("ix_component_events_packet", table_name="component_evidence_events")
    op.drop_index("ix_component_events_zone_time", table_name="component_evidence_events")
    op.drop_index("ix_component_events_component_time", table_name="component_evidence_events")
    op.drop_table("component_evidence_events")
