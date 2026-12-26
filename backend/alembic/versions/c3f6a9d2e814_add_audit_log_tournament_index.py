"""index audit log entries by tournament

Revision ID: c3f6a9d2e814
Revises: 5e7c1b9d3a42
Create Date: 2026-12-24

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c3f6a9d2e814"
down_revision: str | Sequence[str] | None = "5e7c1b9d3a42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_audit_log_entries_tournament_id_id", "audit_log_entries", ["tournament_id", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_audit_log_entries_tournament_id_id", table_name="audit_log_entries")
