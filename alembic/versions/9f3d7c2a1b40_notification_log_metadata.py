"""add notification log metadata

Revision ID: 9f3d7c2a1b40
Revises: 5b4ae8174181
Create Date: 2026-12-31 15:55:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "9f3d7c2a1b40"
down_revision: str | Sequence[str] | None = "5b4ae8174181"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "notification_log",
        sa.Column(
            "metadata_json",
            postgresql.JSONB().with_variant(sa.JSON(), "sqlite"),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("notification_log", "metadata_json")
