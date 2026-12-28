"""merge member_invite_sent with main

Invitations an import queued before this deploy still carry the import_email_sent audit entry
the outbox writes once they're sent, so those are renamed like the logged ones in 09438f58a6be.

Revision ID: 7d2b94e1c0fa
Revises: 09438f58a6be, 2c2699c6fb64
Create Date: 2026-12-24

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7d2b94e1c0fa"
down_revision: str | Sequence[str] | None = ("09438f58a6be", "2c2699c6fb64")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE email_outbox SET audit = jsonb_set(jsonb_set(audit::jsonb, '{action}', "
        "'\"member_invite_sent\"'), '{extra_data,source}', '\"import\"')::json "
        "WHERE status = 'queued' AND audit->>'action' = 'import_email_sent'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE email_outbox SET audit = (jsonb_set(audit::jsonb, '{action}', "
        "'\"import_email_sent\"') #- '{extra_data,source}')::json "
        "WHERE status = 'queued' AND audit->>'action' = 'member_invite_sent' "
        "AND audit->'extra_data'->>'source' = 'import'"
    )
