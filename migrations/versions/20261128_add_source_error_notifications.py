"""Persist source access errors and once-per-outage notification state.

Revision ID: 20261128sourceerrors
Revises: 20261128pending
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261128sourceerrors"
down_revision: Union[str, Sequence[str], None] = "20261128pending"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("sources", sa.Column("last_error", sa.Text(), nullable=True))
    op.add_column(
        "sources",
        sa.Column("last_error_email_sent_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("sources", "last_error_email_sent_at")
    op.drop_column("sources", "last_error")
