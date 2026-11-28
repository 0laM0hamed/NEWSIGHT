"""Add stable fingerprints to alert items.

Revision ID: 20261128fingerprint
Revises: 20261126snapshot
"""
import hashlib
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261128fingerprint"
down_revision: Union[str, Sequence[str], None] = "20261126snapshot"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("items", sa.Column("fingerprint", sa.String(length=64), nullable=True))

    items = sa.table(
        "items",
        sa.column("id"),
        sa.column("content", sa.Text()),
        sa.column("fingerprint", sa.String(length=64)),
    )
    connection = op.get_bind()
    for item_id, content in connection.execute(sa.select(items.c.id, items.c.content)):
        fingerprint = hashlib.sha256((content or "").encode("utf-8")).hexdigest()
        connection.execute(
            items.update()
            .where(items.c.id == item_id)
            .values(fingerprint=fingerprint)
        )

    op.alter_column(
        "items",
        "fingerprint",
        existing_type=sa.String(length=64),
        nullable=False,
    )


def downgrade() -> None:
    op.drop_column("items", "fingerprint")
