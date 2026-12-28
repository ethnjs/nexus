"""add email_domains to universities

Revision ID: e1b6d4f82a35
Revises: d5f8a3c61e27
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1b6d4f82a35"
down_revision: str | Sequence[str] | None = "d5f8a3c61e27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The startup seed skips universities that already exist, so theirs are filled here. An admin
# added Mt. SAC in production, so it isn't in the seed.
DOMAINS = {
    "University of California, Irvine": "uci.edu",
    "University of California, Los Angeles": "ucla.edu",
    "University of Southern California": "usc.edu",
    "University of California, San Diego": "ucsd.edu",
    "University of California, Santa Barbara": "ucsb.edu",
    "Stanford University": "stanford.edu",
    "University of California, Berkeley": "berkeley.edu",
    "University of California, Davis": "ucdavis.edu",
    "California Institute of Technology": "caltech.edu",
    "University of California, Riverside": "ucr.edu",
    "University of California, Santa Cruz": "ucsc.edu",
    "University of California, Merced": "ucmerced.edu",
    "Harvey Mudd College": "hmc.edu",
    "Mt. San Antonio College": "mtsac.edu",
}


def upgrade() -> None:
    op.add_column(
        "universities",
        sa.Column("email_domains", sa.JSON(), server_default="[]", nullable=False),
    )
    universities = sa.table(
        "universities", sa.column("name", sa.String), sa.column("email_domains", sa.JSON)
    )
    for name, domain in DOMAINS.items():
        op.execute(
            universities.update().where(universities.c.name == name).values(email_domains=[domain])
        )


def downgrade() -> None:
    op.drop_column("universities", "email_domains")
