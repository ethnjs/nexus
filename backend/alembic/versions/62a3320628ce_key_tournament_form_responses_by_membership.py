"""key tournament form responses by membership

Moves each tournament-form response from its user to that user's membership in
the form's tournament, so deleting a membership cascades to its responses.
Chapter-form responses keep user_id.

Revision ID: 62a3320628ce
Revises: f7a3d8e2c614
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "62a3320628ce"
down_revision: str | Sequence[str] | None = "f7a3d8e2c614"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "form_responses",
        sa.Column(
            "membership_id",
            sa.Integer(),
            sa.ForeignKey("tournament_memberships.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.alter_column("form_responses", "user_id", existing_type=sa.Integer(), nullable=True)
    op.execute(
        "UPDATE form_responses AS r "
        "SET membership_id = m.id, user_id = NULL "
        "FROM forms AS f, tournament_memberships AS m "
        "WHERE f.id = r.form_id AND f.owner_type = 'tournament' "
        "AND m.tournament_id = f.tournament_id AND m.user_id = r.user_id"
    )
    op.create_unique_constraint(
        "uq_form_response_per_membership", "form_responses", ["form_id", "membership_id"]
    )
    op.create_check_constraint(
        "ck_form_response_owner_exclusive",
        "form_responses",
        "(membership_id IS NULL) <> (user_id IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_form_response_owner_exclusive", "form_responses", type_="check")
    op.drop_constraint("uq_form_response_per_membership", "form_responses", type_="unique")
    op.execute(
        "UPDATE form_responses AS r SET user_id = m.user_id "
        "FROM tournament_memberships AS m WHERE m.id = r.membership_id"
    )
    op.alter_column("form_responses", "user_id", existing_type=sa.Integer(), nullable=False)
    op.drop_column("form_responses", "membership_id")
