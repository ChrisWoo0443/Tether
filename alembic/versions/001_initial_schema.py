"""Initial Tether schema.

Revision ID: 001_initial
Revises:
Create Date: 2026-12-26
"""

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _statements(sql: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        buf.append(line)
        if stripped.endswith(";"):
            statement = "\n".join(buf).strip()
            if statement:
                parts.append(statement)
            buf = []
    if buf:
        trailing = "\n".join(buf).strip()
        if trailing:
            parts.append(trailing)
    return parts


def upgrade() -> None:
    schema_path = Path(__file__).resolve().parents[2] / "sql" / "schema.sql"
    bind = op.get_bind()
    for statement in _statements(schema_path.read_text(encoding="utf-8")):
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql("DROP TABLE IF EXISTS delivery_attempts CASCADE")
    bind.exec_driver_sql("DROP TABLE IF EXISTS deliveries CASCADE")
    bind.exec_driver_sql("DROP TABLE IF EXISTS events CASCADE")
    bind.exec_driver_sql("DROP TABLE IF EXISTS endpoints CASCADE")
    bind.exec_driver_sql("DROP TABLE IF EXISTS tenants CASCADE")
