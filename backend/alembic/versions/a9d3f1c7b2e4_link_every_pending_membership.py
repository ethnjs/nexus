"""link every pending membership to its account

A pending member's account is now linked when they're invited rather than when they accept, so
only a guest has no account. Unlinked pending memberships are linked to the account with their
entered email. Any left over, whose account was deleted or is already a member of that tournament,
become guests, keeping their data.

Revision ID: a9d3f1c7b2e4
Revises: f2c8a4d6e1b9
Create Date: 2026-12-02 18:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a9d3f1c7b2e4"
down_revision: str | Sequence[str] | None = "f2c8a4d6e1b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE tournament_memberships AS m
        SET user_id = u.id
        FROM membership_people AS p, users AS u
        WHERE p.membership_id = m.id
          AND m.user_id IS NULL
          AND NOT m.is_guest
          AND lower(p.email) = lower(u.email)
          AND NOT EXISTS (
            SELECT 1 FROM tournament_memberships AS o
            WHERE o.tournament_id = m.tournament_id AND o.user_id = u.id
          )
        """
    )
    op.execute(
        "UPDATE tournament_memberships SET is_guest = true WHERE user_id IS NULL AND NOT is_guest"
    )
    op.drop_constraint("ck_membership_accepted_linked", "tournament_memberships", type_="check")
    op.create_check_constraint(
        "ck_membership_linked", "tournament_memberships", "is_guest OR user_id IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_constraint("ck_membership_linked", "tournament_memberships", type_="check")
    op.create_check_constraint(
        "ck_membership_accepted_linked",
        "tournament_memberships",
        "accepted_at IS NULL OR user_id IS NOT NULL",
    )
