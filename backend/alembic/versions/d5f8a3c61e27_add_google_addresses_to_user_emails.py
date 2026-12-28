"""add connected Google addresses to user_emails

Revision ID: d5f8a3c61e27
Revises: b7e2c94d1a60
Create Date: 2026-12-26

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5f8a3c61e27"
down_revision: str | Sequence[str] | None = "b7e2c94d1a60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE oauth_identities SET email_at_provider = lower(email_at_provider)"
        " WHERE provider = 'google'"
    )
    # Google runs the mail for Gmail, so a connected Gmail address is proven. Any other waits for
    # a code. An address another account holds stays there. Labels match clear_label in
    # app/core/user_emails.py.
    op.execute(
        r"""
        INSERT INTO user_emails (user_id, email, label, is_primary, verified_at, created_at)
        SELECT user_id, address,
            CASE
                WHEN domain ~ '\.edu$|(^|\.)k12\.[a-z]{2}\.us$' THEN 'school'
                WHEN domain IN (
                    'aol.com', 'gmail.com', 'googlemail.com', 'hotmail.com', 'icloud.com',
                    'live.com', 'mac.com', 'me.com', 'msn.com', 'outlook.com', 'proton.me',
                    'protonmail.com', 'yahoo.com'
                ) THEN 'personal'
            END,
            false,
            CASE WHEN domain IN ('gmail.com', 'googlemail.com') THEN created_at END,
            now()
        FROM (
            SELECT id, user_id, created_at, email_at_provider AS address,
                substring(email_at_provider FROM '[^@]*$') AS domain
            FROM oauth_identities
            WHERE provider = 'google' AND email_at_provider IS NOT NULL
        ) connections
        ORDER BY id
        ON CONFLICT (email) DO NOTHING
        """
    )


def downgrade() -> None:
    """The added addresses stay: nothing tells them from ones their owners added."""
