"""share saved filters between pages

Revision ID: c5a7e2904fd1
Revises: b8d14f6e3c70
Create Date: 2026-12-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c5a7e2904fd1"
down_revision: str | Sequence[str] | None = "b8d14f6e3c70"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Each page's old surface: the table whose list it now shares, and the page's name.
_MOVED = {
    "assignment_card": ("members_table", "Assignments"),
    "zones_members": ("members_table", "Zones"),
    "assignments_events": ("events_table", "Assignments"),
    "buildings_events": ("events_table", "Buildings"),
}

_saved = sa.table(
    "saved_filters",
    sa.column("id", sa.Integer),
    sa.column("user_id", sa.Integer),
    sa.column("tournament_id", sa.Integer),
    sa.column("surface", sa.String),
    sa.column("name", sa.String),
    sa.column("filter", sa.JSON),
)


def upgrade() -> None:
    """Where the shared list already has the name, an identical filter is dropped and a
    different one gets its page added to its name."""
    conn = op.get_bind()
    rows = conn.execute(sa.select(_saved).order_by(_saved.c.id)).all()
    taken = {
        (r.user_id, r.tournament_id, r.surface, r.name): r.filter
        for r in rows
        if r.surface not in _MOVED
    }
    for row in rows:
        if row.surface not in _MOVED:
            continue
        surface, page = _MOVED[row.surface]
        key = (row.user_id, row.tournament_id, surface)
        if taken.get((*key, row.name)) == row.filter:
            conn.execute(_saved.delete().where(_saved.c.id == row.id))
            continue
        name = row.name
        attempt = 1
        while (*key, name) in taken:
            suffix = f" ({page})" if attempt == 1 else f" ({page} {attempt})"
            name = row.name[: 100 - len(suffix)] + suffix
            attempt += 1
        taken[(*key, name)] = row.filter
        conn.execute(
            _saved.update().where(_saved.c.id == row.id).values(surface=surface, name=name)
        )


def downgrade() -> None:
    # Which page a filter was saved on isn't kept, and the old code reads these surfaces too.
    pass
