"""move display configs to their own table

Revision ID: b8d14f6e3c70
Revises: f2c7e5a91b46
Create Date: 2026-12-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8d14f6e3c70"
down_revision: str | Sequence[str] | None = "f2c7e5a91b46"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tournament_display_configs",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tournament_id"], ["tournaments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "tournament_id"),
    )
    op.create_index(
        "ix_tournament_display_configs_tournament_id",
        "tournament_display_configs",
        ["tournament_id"],
    )
    op.execute(
        """
        INSERT INTO tournament_display_configs (user_id, tournament_id, config)
        SELECT user_id, tournament_id, display_config
        FROM tournament_memberships
        WHERE user_id IS NOT NULL AND display_config::text <> '{}'
        """
    )
    op.drop_column("tournament_memberships", "display_config")


def downgrade() -> None:
    op.add_column(
        "tournament_memberships",
        sa.Column("display_config", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
    )
    op.execute(
        """
        UPDATE tournament_memberships m
        SET display_config = c.config
        FROM tournament_display_configs c
        WHERE c.user_id = m.user_id AND c.tournament_id = m.tournament_id
        """
    )
    op.drop_table("tournament_display_configs")
