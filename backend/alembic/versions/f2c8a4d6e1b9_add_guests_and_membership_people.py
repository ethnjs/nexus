"""add guests and membership people

A membership can now have no account: a guest staff added, or a pending member whose account isn't
linked yet. Who they are lives in membership_people. Existing memberships are all members with an
account, so nothing is backfilled.

Revision ID: f2c8a4d6e1b9
Revises: e3b7a1d94c08
Create Date: 2026-12-02 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2c8a4d6e1b9"
down_revision: str | Sequence[str] | None = "e3b7a1d94c08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("tournament_memberships", "user_id", existing_type=sa.Integer(), nullable=True)
    op.add_column(
        "tournament_memberships",
        sa.Column("is_guest", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.alter_column("tournament_memberships", "is_guest", server_default=None)
    op.create_check_constraint(
        "ck_membership_guest_unlinked",
        "tournament_memberships",
        "NOT is_guest OR (user_id IS NULL AND accepted_at IS NULL)",
    )
    op.create_check_constraint(
        "ck_membership_accepted_linked",
        "tournament_memberships",
        "accepted_at IS NULL OR user_id IS NOT NULL",
    )

    op.create_table(
        "membership_people",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("membership_id", sa.Integer(), nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("first_name", sa.String(length=100), nullable=True),
        sa.Column("last_name", sa.String(length=100), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("pronouns", sa.String(length=100), nullable=True),
        sa.Column("student_status", sa.String(length=255), nullable=True),
        sa.Column("university_id", sa.Integer(), nullable=True),
        sa.Column("employer", sa.String(length=255), nullable=True),
        sa.Column("year_level", sa.Integer(), nullable=True),
        sa.Column("major", sa.String(length=255), nullable=True),
        sa.Column("graduation_year", sa.Integer(), nullable=True),
        sa.Column("shirt_size", sa.String(length=16), nullable=True),
        sa.Column("dietary_restriction", sa.String(length=255), nullable=True),
        sa.Column("competition_experience", sa.Text(), nullable=True),
        sa.Column("volunteer_experience", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["membership_id"], ["tournament_memberships.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["tournament_id"], ["tournaments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["university_id"], ["universities.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("membership_id"),
    )
    op.create_index(op.f("ix_membership_people_id"), "membership_people", ["id"])
    op.create_index(
        "uq_membership_person_email",
        "membership_people",
        ["tournament_id", sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_membership_person_email", table_name="membership_people")
    op.drop_index(op.f("ix_membership_people_id"), table_name="membership_people")
    op.drop_table("membership_people")
    op.drop_constraint("ck_membership_accepted_linked", "tournament_memberships", type_="check")
    op.drop_constraint("ck_membership_guest_unlinked", "tournament_memberships", type_="check")
    op.drop_column("tournament_memberships", "is_guest")
    # Fails while a guest or unlinked pending member exists; remove them first.
    op.alter_column("tournament_memberships", "user_id", existing_type=sa.Integer(), nullable=False)
