"""Add delivery_timeline for finished-run stepping.

Revision ID: 002_delivery_timeline
Revises: 001_initial
Create Date: 2026-12-26
"""

from collections.abc import Sequence

from alembic import op

revision: str = "002_delivery_timeline"
down_revision: str | None = "001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS delivery_timeline (
            id           BIGSERIAL PRIMARY KEY,
            delivery_id  UUID NOT NULL REFERENCES deliveries (id) ON DELETE CASCADE,
            kind         TEXT NOT NULL
                         CHECK (kind IN (
                             'queued', 'claimed', 'post_started', 'attempt_finished',
                             'retry_scheduled', 'succeeded', 'dead_letter', 'reaped', 'replayed'
                         )),
            occurred_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            detail       JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    bind.exec_driver_sql(
        """
        CREATE INDEX IF NOT EXISTS idx_delivery_timeline_delivery
            ON delivery_timeline (delivery_id, occurred_at, id)
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql("DROP INDEX IF EXISTS idx_delivery_timeline_delivery")
    bind.exec_driver_sql("DROP TABLE IF EXISTS delivery_timeline CASCADE")
