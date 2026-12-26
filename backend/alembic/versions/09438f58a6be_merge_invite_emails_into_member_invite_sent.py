"""merge import and guest-switch invite emails into member_invite_sent

Renames every import_email_sent entry to member_invite_sent with "source": "import". Each
member_switched entry with "emailed": true gets a member_invite_sent entry beside it, with
"source": "switch", the same actor and time, and "status": "sent", since the switch logged
only that the email was queued. Its "kind" wasn't recorded, so it's left out.

The downgrade deletes every "switch" and "members" entry, including ones logged after this
upgrade, and renames the "import" entries back.

Revision ID: 09438f58a6be
Revises: c4e8a2f6d1b3
Create Date: 2026-12-13

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "09438f58a6be"
down_revision: str | Sequence[str] | None = "c4e8a2f6d1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _data(extra_data: dict | str | None) -> dict:
    return extra_data if isinstance(extra_data, dict) else json.loads(extra_data or "{}")


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, extra_data FROM audit_log_entries WHERE action = 'import_email_sent'")
    ).all()
    for entry_id, extra_data in rows:
        conn.execute(
            sa.text(
                "UPDATE audit_log_entries SET action = 'member_invite_sent', "
                "extra_data = CAST(:data AS json) WHERE id = :id"
            ),
            {"data": json.dumps({**_data(extra_data), "source": "import"}), "id": entry_id},
        )

    switches = conn.execute(
        sa.text(
            "SELECT tournament_id, actor_id, actor_name, actor_email, target_id, extra_data, "
            "created_at FROM audit_log_entries WHERE action = 'member_switched'"
        )
    ).all()
    for tournament_id, actor_id, actor_name, actor_email, target_id, extra_data, at in switches:
        data = _data(extra_data)
        if not data.get("emailed"):
            continue
        conn.execute(
            sa.text(
                "INSERT INTO audit_log_entries (tournament_id, actor_id, actor_name, "
                "actor_email, action, target_type, target_id, extra_data, created_at) VALUES "
                "(:tournament_id, :actor_id, :actor_name, :actor_email, 'member_invite_sent', "
                "'membership', :target_id, CAST(:data AS json), :created_at)"
            ),
            {
                "tournament_id": tournament_id,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "actor_email": actor_email,
                "target_id": target_id,
                "data": json.dumps(
                    {
                        "email": data.get("email"),
                        "name": data.get("name"),
                        "status": "sent",
                        "source": "switch",
                    }
                ),
                "created_at": at,
            },
        )


def downgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, extra_data FROM audit_log_entries WHERE action = 'member_invite_sent'")
    ).all()
    for entry_id, extra_data in rows:
        data = _data(extra_data)
        if data.pop("source", None) != "import":
            conn.execute(sa.text("DELETE FROM audit_log_entries WHERE id = :id"), {"id": entry_id})
            continue
        conn.execute(
            sa.text(
                "UPDATE audit_log_entries SET action = 'import_email_sent', "
                "extra_data = CAST(:data AS json) WHERE id = :id"
            ),
            {"data": json.dumps(data), "id": entry_id},
        )
