"""move account emails to user_emails

Revision ID: a4d81f6c2b97
Revises: c3f6a9d2e814
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4d81f6c2b97"
down_revision: str | Sequence[str] | None = "c3f6a9d2e814"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_emails",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("label", sa.String(length=16), nullable=True),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("email = lower(email)", name="ck_user_emails_lowercase"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_user_emails_user_id", "user_emails", ["user_id"])
    op.create_index(
        "uq_user_emails_primary",
        "user_emails",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_primary"),
    )

    # Confirming an email change used to store the address as typed, so two accounts can hold the
    # same one in different letter case.
    clashes = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT string_agg(id::text, ', ' ORDER BY id) FROM users"
                " GROUP BY lower(email) HAVING count(*) > 1"
            )
        )
        .scalars()
        .all()
    )
    if clashes:
        raise RuntimeError(
            "These users share an email that differs only by letter case. Change one of each pair,"
            f" then migrate again: {'; '.join(clashes)}"
        )

    # When an address was verified isn't recorded, so the account's creation stands in for it.
    # The labels match clear_label in app/core/user_emails.py.
    op.execute(
        r"""
        INSERT INTO user_emails (user_id, email, label, is_primary, verified_at, created_at)
        SELECT id, address,
            CASE
                WHEN domain ~ '\.edu$|(^|\.)k12\.[a-z]{2}\.us$' THEN 'school'
                WHEN domain IN (
                    'aol.com', 'gmail.com', 'googlemail.com', 'hotmail.com', 'icloud.com',
                    'live.com', 'mac.com', 'me.com', 'msn.com', 'outlook.com', 'proton.me',
                    'protonmail.com', 'yahoo.com'
                ) THEN 'personal'
            END,
            true,
            CASE WHEN email_verified THEN created_at END,
            created_at
        FROM (
            SELECT id, email_verified, created_at, lower(email) AS address,
                substring(lower(email) FROM '[^@]*$') AS domain
            FROM users
        ) accounts
        ORDER BY id
        """
    )

    op.drop_index("ix_users_email", table_name="users")
    op.drop_column("users", "email")
    op.drop_column("users", "email_verified")


def downgrade() -> None:
    op.add_column("users", sa.Column("email", sa.String(length=255), nullable=True))
    op.add_column(
        "users",
        sa.Column("email_verified", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute(
        """
        UPDATE users
        SET email = user_emails.email, email_verified = user_emails.verified_at IS NOT NULL
        FROM user_emails
        WHERE user_emails.user_id = users.id AND user_emails.is_primary
        """
    )
    op.alter_column("users", "email", nullable=False)
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.drop_table("user_emails")
