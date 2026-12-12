"""drop ranked choice allow_duplicates

A ranked choice question never lets one option take two ranks now, so the setting is gone from
every stored config. Downgrading puts it back as false, which a form that had it on loses.

Revision ID: d7a4c2e9b1f6
Revises: ab3a06ab9bb2
Create Date: 2026-11-28 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d7a4c2e9b1f6"
down_revision: str | Sequence[str] | None = "ab3a06ab9bb2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE form_fields
            SET config = (config::jsonb - 'allow_duplicates')::json
            WHERE config IS NOT NULL AND config::jsonb ? 'allow_duplicates'
            """
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE form_fields
            SET config = jsonb_set(config::jsonb, '{allow_duplicates}', 'false')::json
            WHERE question_type = 'ranked_choice' AND config IS NOT NULL
            """
        )
    )
