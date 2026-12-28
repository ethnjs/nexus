# Security log

`user_audit_entries` records sign-ins and changes to how an account is signed in to, whether its owner or an admin made them. Users read their own at `GET /users/me/security-log/`, and admins read everyone's at `GET /admin/security-log/`. It's separate from a tournament's audit log (`audit-log-conventions.md`), but names actions the same way. Failed sign-ins aren't logged.

## Writing an entry

- The user did it: `log_security_action(db, user, ACTION, client=client, session=session)`, with `client` from `Depends(get_request_client)`. Leave out `session` when they weren't signed in, such as a password reset.
- An admin did it: `log_admin_action(db, user, ACTION, client=client, session=session)`, with the admin's own `client` and `session`.
- Both flush without committing. `create_session` and the `revoke_*` helpers commit, so log before calling them.
- `create_session` logs every sign-in itself.

## Who sees what, and for how long

- Every entry stores the IP address and browser of whoever acted, admins included.
- Users see their own. For an admin's action they see only that an admin did it (`by_admin`): not which one, nor the IP address or browser.
- Admins see them only on admin actions, where they're the acting admin's. On anything a user did themselves they're always null, because the privacy policy promises that staff don't see a user's.
- Entries are kept forever, including after the account is deleted: the ids become null, and the copied names and emails stay.
- The exception is an under-13 account, whose entries `erase_security_log` deletes with it, both when a first date of birth deletes the account and when an admin deletes one that has `age_locked_at` set or passes `under_13=true`.

## `extra_data` by action

| action | `extra_data` |
|---|---|
| `account_created` | `None`. Signing up, including with an address an import or invitation had already made an account for. |
| `session_created` | `{"email": str \| null, "admin_code": true}`: the address signed in with. `admin_code` is only there when an admin's one-time code was used. |
| `other_sessions_revoked` | `None` |
| `password_set`, `password_changed`, `password_reset` | `None`. `password_set` is the first password on an account in use, and `password_reset` came from an emailed link. |
| `email_added`, `email_verified`, `email_removed` | `{"email": str}` |
| `email_replaced` | `{"old": str, "new": str}`. Google reported a new address, or an admin swapped the primary for one that wasn't on the account. |
| `primary_email_changed` | `{"old": str, "new": str}` |
| `google_connected`, `google_disconnected` | `{"email": str \| null}`. When it also adds or removes the address, that's its own entry. |
| `discord_connected`, `discord_disconnected` | `{"username": str \| null}` |
| `change_undone` | `{"change": str, "email": str, "restored": bool, "primary": str, "removed": [str], "put_back": [str], "google_disconnected": str \| null, "google_reconnected": str \| null}`. `change` (as in `UndoChange`) and `email` are what the link was sent for. The keys from `primary` on are what it changed, each only there when it applies. `restored` is false when another account has something it would have put back. An undo link also sets a new password and signs out every session. |
| `account_deactivated`, `account_deleted` | `None` |
| `account_locked` | `None`. The user changed their date of birth to one under 13. |
| `role_updated`, `status_updated` (admin) | `{"old": str, "new": str}` |
| `sign_in_code_issued` (admin) | `None` |
| `password_reset_sent`, `email_unblocked` (admin) | `{"email": str}` |
