"""add announcements

Revision ID: c4a8f2d61e97
Revises: b5e1f7a4d093
Create Date: 2026-12-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4a8f2d61e97"
down_revision: str | Sequence[str] | None = "b5e1f7a4d093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "announcements",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("send_key", sa.String(length=36), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("heading", sa.String(length=255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("button_label", sa.String(length=64), nullable=True),
        sa.Column("button_url", sa.String(length=2048), nullable=True),
        sa.Column("recipient_count", sa.Integer(), nullable=False),
        sa.Column("sent_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["sent_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("send_key"),
    )
    op.add_column("email_outbox", sa.Column("announcement_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_email_outbox_announcement_id"), "email_outbox", ["announcement_id"])
    op.create_foreign_key(
        "email_outbox_announcement_id_fkey",
        "email_outbox",
        "announcements",
        ["announcement_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("email_outbox_announcement_id_fkey", "email_outbox", type_="foreignkey")
    op.drop_index(op.f("ix_email_outbox_announcement_id"), table_name="email_outbox")
    op.drop_column("email_outbox", "announcement_id")
    op.drop_table("announcements")
