"""Allow unsent notifications to remain pending for retry.

Revision ID: 20261128pending
Revises: 20261128fingerprint
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261128pending"
down_revision: Union[str, Sequence[str], None] = "20261128fingerprint"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "notifications",
        "sent_at",
        existing_type=sa.DateTime(timezone=True),
        existing_server_default=sa.text("now()"),
        nullable=True,
        server_default=None,
    )


def downgrade() -> None:
    notifications = sa.table(
        "notifications",
        sa.column("sent_at", sa.DateTime(timezone=True)),
    )
    connection = op.get_bind()
    pending_count = connection.execute(
        sa.select(sa.func.count())
        .select_from(notifications)
        .where(notifications.c.sent_at.is_(None))
    ).scalar_one()
    if pending_count:
        raise RuntimeError("Cannot downgrade while unsent notifications are pending.")

    op.alter_column(
        "notifications",
        "sent_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )
