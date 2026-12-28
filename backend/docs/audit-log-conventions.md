# Audit log conventions

The tournament audit log records who did what, to what, and when. Actions are defined in `app/core/tournament/audit.py` and written with `log_action()`.

## Writing an entry

- **`action`** is snake_case `{noun}_{past_participle}` (`role_created`, `join_code_deactivated`). Define it as a constant in `audit.py`; never pass an inline string.
- **`target_type`** is the singular snake_case name of the affected model (`"role"`, `"track"`, `"tournament"`).
- **`target_id`** is the affected row's id. Leave it `None` when the action touches several rows, and list them in `extra_data` instead.
- **`extra_data`** is a dict of whatever the action name and target don't already say, or `None` when there's nothing to add.
- `log_action()` copies the actor's current name and email into `actor_name` and `actor_email`, so the entry still names them after their account is deleted and `actor_id` becomes null.
- `log_action()` strips NUL characters and lone surrogates from `extra_data`, since searching the log casts it to `jsonb`, which rejects them.
- `log_action()` never commits. Call it before the route's own `db.commit()`, so the entry is written in the same transaction as the action.

Adding an action means adding it to `ALL_ACTIONS` in `audit.py`, to `ACTION_LABELS` and `DESCRIBERS` in `frontend/lib/auditLog.tsx`, and to `ACTION_GROUPS` in `frontend/lib/auditLogFilters.ts`. The lists are kept in sync by hand.

## `extra_data` by action

Shapes differ between actions, and sometimes between variants of one action. Check this table rather than copying a neighboring action.

| action | `extra_data` |
|---|---|
| `role_created` | `{"label": str, "rank": int, "permissions": [str]}` |
| `role_updated` (single role) | `{"changes": [{"field": str, "old": any, "new": any}]}`. A `permissions` change is recorded as `{"field": "permissions", "added": [str], "removed": [str]}` instead. |
| `role_updated` (bulk reorder) | `{"bulk_reorder": {"before": [{"role_id": int, "label": str, "rank": int}], "after": [...]}}`. Both sides list every role in the tournament, so unmoved roles anchor the diff. Logged only when a rank changed, and with no `target_id`. Older entries used `{"bulk_reorder": [{"role_id", "label", "old", "new"}]}`, listing changed roles only. |
| `role_deleted` | `{"label": str, "rank": int, "members_affected": int}` |
| `join_code_created` | `{"code": str, "label": str \| null, "expires_in_hours": int \| null, "expires_at": str \| null, "roles": [str]}`. `roles` holds role labels and is missing from older entries. |
| `join_code_updated` | Any of `{"changes": {"label": {"old", "new"}, "roles": {"old": [str], "new": [str]}}, "add_hours": int, "expires_at": {"old", "new"}}`, only for what changed |
| `join_code_deactivated` | `{"code": str}` |
| `invite_email_sent` | `{"join_code": str, "label": str \| null, "batch": str, "batch_size": int, "recipients": [{"email": str, "status": "sent" \| "failed"}]}`. Written by the email outbox once the email is sent or fails for good, one entry per email, so `recipients` has one item. `batch` is shared by every email of one request and `batch_size` counts them; `GET /tournaments/{id}/audit-log/` returns each batch once, as its newest entry with every recipient of the batch, each with its email's `report` if there is one (filters pick the batches, not the recipients). Older entries have no `batch` and list every address of one request. An address that bounced or complained before is logged `failed` when the invite is requested. `sent` means the email provider accepted the message, not that it was delivered. An accepted email also has `"message_id": str`, the provider's id for it, and gains `"report": "bounce" \| "complaint"` if SES later reports one; entries from before these were added have neither. The audit log's Emails tab reads these entries and `member_invite_sent` ones, so keep the shape stable. Entries logged as `staff_invite_sent` were rewritten to this shape by migration `a4c91d7e3b52`. |
| `tournament_updated` | `{"changes": [{"field": str, "old": any, "new": any}]}`, only for what changed. Fields are named as in `TournamentUpdate`. |
| `tournament_verified` | `{"is_verified": bool}` |
| `tournament_request_created` | `{"kind": "verification" \| "email_limit", "note": str, "requested_limit": int \| null}`, with `target_type="tournament_request"`. An approval is logged as the change it makes, `tournament_verified` or `email_limit_updated`. |
| `tournament_request_declined` | `{"kind": "verification" \| "email_limit", "reason": str}`, with `target_type="tournament_request"` |
| `email_limit_updated` | `{"old": int, "new": int}`, in emails per 24 hours, with the default filled in |
| `tournament_archived` | `None` when archived by hand. The hourly auto-archive job logs `{"auto_archived": true}`. |
| `tournament_unarchived` | `None` |
| `ownership_transferred` | `{"old": {"id": int \| null, "name": str}, "new": {"id": int, "name": str}}` |
| `track_created` | `{"name": str}` |
| `track_updated` | `{"name": str, "changes": [{"field": str, "old": any, "new": any}]}`, only for what changed. `name` is as saved. `university`, `default_role` and `zone_default_role` are names, not ids, and dates are ISO days. |
| `track_delete_pending` | `{"name": str, "blocked_by": [str]}` when shifts, events or form fields still point at the track. A track with no blockers is deleted at once and logs `{"name": str, "blocked_by": [], "purged_immediately": true}`. |
| `track_delete_cancelled` | `{"name": str}` |
| `track_purged` | `{"name": str, "member_rows_deleted": int}`. Logged when the last blocker on a pending track is removed, as a side effect of that edit. |
| `event_created` | `{"name": str, "division": str \| null, "source": "manual" \| "season"}`. Loading the season's events logs one entry for each. |
| `event_updated` | `{"name": str, "division": str \| null, "changes": [{"field": str, "old": any, "new": any}]}`, only for what changed. `name` and `division` are as saved. `tracks` lists track names and `shifts` lists `{"label": str, "track": str}`, whole on both sides. A change to what the event has on one track (`building`, `rooms`, `floor`, `needs`, `over_18_needed`, `over_21_needed`) adds `"track": str`; `needs` lists strings like `"2 Volunteer"`. Event panels save each field as it's edited, so one edit can be several entries. |
| `event_deleted` | `{"name": str, "division": str \| null}` |
| `shift_created`, `shift_deleted` | `{"label": str, "track": str, "start": str, "end": str}`, with ISO times in UTC |
| `shift_updated` | `{"label": str, "track": str, "changes": [{"field": str, "old": any, "new": any}]}`, only for what changed among `label`, `track`, `start` and `end`. `label` and `track` are as saved. |
| `zone_created`, `zone_deleted` | `{"name": str, "track": str}` |
| `zone_updated` | `{"name": str, "track": str, "changes": [{"field": str, "old": any, "new": any}]}`, only for what changed. `name` is as saved. `contents` lists the zone's rules by name, whole on both sides. Moving a rule between zones logs an entry for each. |
| `assignment_created`, `assignment_updated`, `assignment_deleted` | `{"name": str, "email": str \| null, "removed": [place], "added": [place]}`, with `target_type="membership"`. One entry per member per change, however many rows it touched: `_created` has only `added`, `_deleted` only `removed`, and a move or a role change is an `_updated` with both. A place is `{"event": str, "division": str \| null, "shift": str \| null, "track": str, "role": str}` or `{"zone": str, "track": str, "role": str}`. `name` and `email` are as staff see them. Assignments that change as a side effect of deleting or editing an event, shift, track or zone aren't logged. Older entries hold ids instead (`{"event_id", "membership_id", "role_id", "shift_id", "role_granted"}`). |
| `building_created` | `{"name": str, "tracks": [str]}` |
| `building_updated` | `{"name": str, "changes": [{"field": str, "old": any, "new": any}]}`, only for what changed among `name`, `short_name`, and `tracks` (track names, whole on both sides). `name` is as saved. |
| `building_deleted` | `{"name": str, "rooms": int, "locations_cleared": int}`: the rooms deleted with it and the event locations that were in them. Those rooms don't get entries of their own. |
| `room_created`, `room_deleted` | `{"name": str, "building": str}`. Adding a list of rooms logs an entry for each new one. |
| `room_updated` | `{"name": str, "building": str, "changes": [{"field": str, "old": any, "new": any}]}`, only for what changed among `name` and `floor` (null when it comes from the name) |
| `data_exported` | `{"preset": str, "track": str, "role": str, "division": str, "output": "copy" \| "csv" \| "txt", "fields": [str], "columns": [str]}`. Reported by the browser after a copy or download, since exports are built client-side. `fields` lists the roster field groups read, and is what the log shows for a built-in, which has no `columns`. `track` is present when the export is limited to one track, `role` for TORUS, `division` for Duosmium, and `columns` for a custom preset. |
| `form_imported` | `{"form_id": str, "form_name": str, "source": "upload" \| "google_sheet", "rows": int, "imported": int, "invited_user_ids": [int], "membership_ids": [int], "response_ids": [str], "overwritten_response_ids": [str], "emailed": [str]}`, with `target_type="form"`. The id lists record what the import created (new memberships only), so it can be undone later; `overwritten_response_ids` were deleted. `emailed` lists the sign-up and sign-in emails queued. |
| `account_created` | `{"email": str, "name": str, "source": "import", "form_id": str, "form_name": str, "guest": false}`, with `target_type="user"`. Logged by an import for each account it creates, beside `form_imported`. |
| `member_joined` | `{"join_code": str, "label": str \| null, "roles": [str]}`, with `target_type="membership"`. Someone new joined with an invite; the actor is the member, and `roles` holds the labels of the roles it gave them. |
| `member_added` | `{"email": str \| null, "name": str, "source": "import" \| "manual", "guest": bool}`, plus `"form_id": str, "form_name": str` for an import, with `target_type="membership"`. Logged by an import for each person it adds to the tournament, and when staff add a guest (`source: "manual"`). `name` is as entered; `email` is null for a guest without one. `guest` is missing from entries logged before guests existed. |
| `member_removed` | `{"name": str, "email": str \| null}`, with `target_type="membership"`. Staff removed someone, whether a member, pending, or a guest. `name` and `email` are as staff saw them. `target_id` names a deleted row. Imports read these entries to avoid adding someone back unasked. |
| `member_left` | `None`, with `target_type="membership"`. A member who had accepted left on their own, or refused to share their age group; the actor is the member. `target_id` names a deleted row. Imports read these entries too. |
| `member_details_updated` | `{"name": str, "email": str \| null, "changes": [{"field": str, "old": any, "new": any}]}`, with `target_type="membership"`. Staff edited what's entered for a guest; only changed fields are listed, the university by name as `university`. `name` and `email` are as entered after the edit, and missing from entries logged before they were added. |
| `member_switched` | `{"name": str, "email": str \| null, "to": "guest" \| "pending"}`, with `target_type="membership"`. Staff switched a member between guest and pending. `name` and `email` are as entered, and missing from entries logged before they were added. The invitation is its own `member_invite_sent` entry; older entries have `"emailed": bool` instead, whether one was queued. |
| `membership_accepted` | `None`, or `member_joined`'s fields when accepted by joining with an invite (missing from older entries), with `target_type="membership"`. Logged when a pending member accepts their invitation, from an import or a switch from guest, or joins by code while it waits for them; the actor is the member. |
| `membership_declined` | `None`, with `target_type="membership"`. Logged when a pending member declines, which makes them a guest. Staff never saw the account, so the actor is null and `actor_name` / `actor_email` are the person as entered, not the account's. In entries from before decliners were kept as guests, `target_id` names a deleted row. |
| `member_roles_updated` | `{"name": str, "email": str \| null, "track": str \| null, "added": [str], "removed": [str]}`, with `target_type="membership"`. Staff changed a member's roles directly, on one track or (null `track`) for the whole tournament. Roles that come from an assignment are in `assignment_*` instead. |
| `member_invite_sent` | `{"email": str \| null, "name": str \| null, "kind": "sign_up" \| "sign_in", "status": "sent" \| "failed", "source": "import" \| "members" \| "switch"}`, plus `"form_id": str, "form_name": str` for an import, with `target_type="membership"`. One entry per invitation to a pending member, queued by `queue_invitation` and written by the email outbox once the email is sent or fails for good, as with `invite_email_sent`, including its `message_id` and `report`. Migration `09438f58a6be` renamed `import_email_sent` entries to this action, and added a `"switch"` entry with no `kind` for each `member_switched` entry that had `"emailed": true`. |
| `form_created` | `{"form_id": str, "form_name": str, "kind": "standard" \| "import"}`, with `target_type="form"`, like every `form_*` action below that names no member. Chapter forms aren't logged because chapters have no audit log. |
| `form_updated` | `{"form_id": str, "form_name": str, "changes": [{"field": str, "old": any, "new": any}]}`, only for what changed among `name`, `title`, `description`, `status`, `allow_response_edits`, `prerequisites`, and an import form's `as_guests` and `sheet_tab`. `form_name` is as saved. `prerequisites` is `[{"roles": [str], "match": "any" \| "all", "inverse": bool}]`. |
| `form_questions_updated` | `{"form_id": str, "form_name": str, "added": [str], "changed": [str], "removed": [str], "reordered": bool}`. One entry per save, listing questions by label. `removed` includes archived questions, and `added` ones brought back. |
| `form_question_deleted` | `{"form_id": str, "form_name": str, "question": str, "answers": int}`. A question and its answers were destroyed, unlike `removed` above. |
| `form_deleted` | `{"form_id": str, "form_name": str}` |
| `onboarding_form_added`, `onboarding_form_removed` | `{"form_id": str, "form_name": str}`, with `target_type="form"` |
| `onboarding_reordered` | `{"before": [str], "after": [str]}`, form names in order |
| `form_response_submitted` | `{"form_id": str, "form_name": str}`, with `target_type="membership"`. A member filled out a form. Responses an import creates are only in `form_imported`. |
| `form_response_updated` | `{"form_id": str, "form_name": str, "changes": [{"question": str, "old": str \| null, "new": str \| null}]}`, with `target_type="membership"`. A member edited their own response. Only answers that changed are listed, as `answer_text` words them, and an edit that changes nothing isn't logged. Null means unanswered. Deleted when the member leaves or is removed from the tournament, or their account is deleted, as their responses are (`delete_answer_edits`). |
| `form_response_deleted` | `{"form_id": str, "form_name": str, "respondent_name": str}`, with `target_type="membership"`. Chapter forms aren't logged because chapters have no audit log. |
| `discord_server_linked` | `{"track_name": str, "guild_id": str, "guild_name": str \| null}`, with `target_type="track"`. Adds `"readded": true` when the bot was added back to a server whose link survived its removal. `guild_id` is a string because Discord ids exceed JavaScript's integer precision. |
| `discord_server_unlinked` | `{"track_name": str, "guild_id": str, "guild_name": str \| null}`, with `target_type="track"` |
| `discord_settings_updated` | `{"track_name": str, "changes": [{"field": str, "old": any, "new": any}]}`, with `target_type="track"`. Fields are `merge_divisions` and `category_grouping`; logged only when one changed. |
