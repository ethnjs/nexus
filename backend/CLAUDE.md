# Backend

Run everything from `backend/` through uv (`uv run ...`); bare `python` may not be the project venv.

```bash
uv run ruff check --fix && uv run ruff format          # the pre-commit hook and CI run the same
uv run ty check                                        # likewise
```

Annotate new functions' parameters and return types. Narrow an optional value with an `is not None` check or `assert`, and keep `# ty: ignore[rule]` for checker limits, not real type errors.

## Layout

- `app/api/routes/`: routers, with `tournament/`, `chapter/`, and `discord/` subpackages, one file per resource. Routers aren't auto-discovered: register a new one in `app/main.py` with `dependencies=[api_key_dependency]`. A router that callers reach without the key, such as Discord's interactions endpoint and the SES webhook (`/webhooks/ses/`), checks the caller's signature itself and is registered with `include_public_router` instead.
- `app/models/models.py`: every NEXUS model, in one file. The Discord tables are in `app/models/discord.py`, which `app/models/__init__.py` imports so they're always registered.
- `app/services/`: email (Amazon SES), the Discord protocol code (`services/discord/`; see `docs/discord.md`), and the Google Sheets and Forms reader for imports. `email_service` builds each email and holds `_send()`, the only call to SES, which only the outbox drain makes (`app/core/email_outbox.py`; see `docs/email-outbox.md`). The tests' autouse `mock_send_email` patches `_send`. Bounces and complaints are recorded from SNS; see `docs/email-bounces.md`.
- `app/db/`: session, startup seeding, and dev scripts (`seed_members.py`, `anonymize_users.py`, documented in `backend/docs/`).
- `scripts/render_emails.py`: renders every email to `tmp_emails/` for previewing without sending; see `docs/email-previews.md`. Add new senders to it.

## Routes

- Every path ends in `/`. With `redirect_slashes=False`, a request without the trailing slash gets a 404.
- Routes are sync `def` with a sync `Session` from `Depends(get_db)`. Queries use `db.query(...)` throughout; match that rather than mixing in `select()`.
- Routes send email with `queue_email(db, to, some_email(...))` from `app/core/email_outbox.py`, in the same transaction as the change, then commit; the leader sends it. Pass `email_code=` or `link_token=` for an email carrying a code or link, so it's dropped once that's dead. It returns `False` for a bounced address. No route waits for a send.
- Declare `response_model`. Schemas exist per *audience* (who may see the data), not per screen or caller.
- Prefer fewer, query-shaped routes over one route per screen. Before adding a route, check whether a query parameter on an existing one covers it. When callers want different amounts of the same data, add a `fields` query: omitting it returns everything, and an unrequested group is absent from the JSON, while `null` always means "no value".
- Gate access on the route with permission dependencies. Don't build a full response and redact it afterwards.
- Look up tournament-scoped rows with `get_scoped_or_404(db, Model, id, tournament_id, "Label")`. It returns 404 for both missing and cross-tournament rows, so ids can't be probed.
- Every tournament write route calls `get_tournament()` then `require_not_archived()`, except unlinking a Discord server, so lobot can still leave a finished tournament's server. Archived tournaments stay readable, so neither dependency enforces it. Form write routes call `require_form_not_archived()`.
- Core helpers raise `HTTPException` directly (`require_*`, `get_*_or_404`). The exception is form validation, which raises `FormFieldValidationError` (a `ValueError`) for routes to turn into a 422.
- Writes to an audited tournament action call `log_action()` before `db.commit()`; see `.claude/rules/audit-log.md`.
- Changes to how an account is signed in to, and admin changes to an account, call `log_security_action()` or `log_admin_action()` before the commit; see `docs/security-log.md`.

## Auth (`app/core/auth.py`)

- Sessions are opaque random tokens, not JWTs. The raw token is in the httpOnly `access_token` cookie; only its SHA-256 hash is stored on a `UserSession` row, with a fixed 7-day expiry.
- A session is created only after an emailed code is entered at `/auth/code/verify/`; `/auth/login/` and `/auth/register/` just start the challenge (`app/core/email_codes.py`). A new sign-in method calls `start_challenge(db, "sign_in", ...)` the same way. `LOGIN_CODES_REQUIRED=false` is the outage switch that skips codes.
- Sensitive routes depend on `require_recent_code`, which returns 403 `step_up_required` unless the session entered a step-up code in the last 10 minutes. Step-up codes go only to the primary address, and a sign-in code doesn't count: it can go to any verified address, so someone who got one address onto an account could otherwise take over the primary. The one exception is adding an invited address from its link (`approved_by_sign_in`).
- Use `get_current_user` / `get_current_session` as dependencies. `require_admin` is for site-wide admin routes only.
- Every path also requires the `X-API-Key` header, which the frontend proxy attaches. `RequestGate` (`app/core/request_gate.py`) checks it, and caps the body at `MAX_REQUEST_BYTES`, before any route reads the body, except on `PUBLIC_PATHS`. `CORSMiddleware` wraps it, so it answers preflights first and adds its headers to the gate's refusals. The check is skipped in `development` and `test` when `API_KEY` is empty; `preview` and `production` refuse to start without one.

## Tournament permissions (`app/core/tournament/permissions.py`)

- Permissions are the `MANAGE_*` constants. `DEFAULT_ROLES` is a template applied on demand (`.../roles/apply-template/`); new tournaments start with no roles. To add a permission, add the constant, add it to the right default roles, and gate routes with it.
- The tournament owner (`Tournament.owner_id`) and site admins hold every permission implicitly.
- Roles are held through `TournamentTrackAssignment` rows; there's no membership-role table. A row is either tournament-wide (`is_tournament_wide`, with no track, event, shift or zone) or scoped to a track and optionally to an event, shift or zone. Holding a role and being staffed are the same row. Read roles through `TournamentMembership.held_roles`, `held_role_details` or `roles_on_track()`. Permissions and rank are track-blind: a role held on any track grants its permissions tournament-wide.
- Granting is bounded (`core/tournament/roles.py`), with the owner and site admins exempt: an actor can only touch roles strictly below their own highest rank, and can only grant permissions they hold themselves, whether by adding a role to a member or a permission to a role. Removing needs only the rank check. A route that creates a role assignment calls `validate_role_action` and `validate_permission_bound`, or `authorize_role_grant` for staffing rows, which skips both when the member already holds the role anywhere.
- Route dependencies:
  - `require_membership()` returns 404, not 403, to non-members.
  - `require_permission(P)`.
  - `require_any_permission(*perms)` covers a resource two different jobs both need.
  - `require_catalog_read(P)` splits member reads from staff reads with `?public=true`.
- Without `manage_members` or ownership, a user can read only their own membership, through `/members/me/`.
- Chapter roles (`app/core/chapters.py`) are a separate, simpler system: `ChapterMembership.role` is `"lead"` or `"officer"`, checked by `require_lead`, `require_officer_or_lead` and `require_chapter_lead_or_admin`.

## Domain notes

- `Tournament` has no date, location or division columns. Those come from its primary `TournamentTrack`s, exposed through properties on `Tournament`.
- A tournament's dates are its own wall-clock days in `Tournament.timezone`, which can't change after creation because shifts are stored as instants. Judge "today" and "ended" with `Tournament.local_today` and `has_ended`, never `date.today()`.
- A zone's event list is derived on every read from its rules (a building, a floor of one, a room, or an event added by hand, most specific winning); it's never stored. See the module docstring in `core/tournament/zones.py`.
- A `TournamentMembership` is an accepted member, a pending invite, or a guest with no account, and the last two carry their details on a `MembershipPerson`. Read `backend/docs/guests-and-pending-members.md` before changing memberships.
- An account has several `user_emails`, one of them the primary (`User.email`, read-only). Create accounts with `new_user()` and look them up with `users_by_email()`, which skips unverified extras. Read `backend/docs/user-emails.md` before changing how addresses are added, matched, or used.
- Forms are the most intricate area. `.claude/rules/forms.md` loads when you touch them.

## Config and startup

- Read settings with `get_settings()`, which is cached; never instantiate `Settings()`. `app_env` is `development`, `preview`, `production`, or `test`.
- A setting a deploy can't run without gets a check in `require_deployed_settings` (`core/config.py`), not in `main.py`, so the Procfile's migrate step and scripts refuse it too. Invalid settings make `get_settings()` log one `ERROR` line per problem and exit, never echoing a value.
- A blank variable (`X=`) counts as unset and takes the default (`env_ignore_empty`), so never give blank its own meaning.
- Log with `logging.getLogger(__name__)`, not `print()`. The root logger goes through `core/log_handler.py`, uvicorn's format; `app`, `discord`, and alembic's migration steps log at INFO, and other libraries at WARNING.
- Startup (skipped under pytest) always seeds canonical events, categories, and universities. In `development` and `preview` it also runs `alembic upgrade head` and seeds the dev accounts. Then every process competes for a Postgres advisory lock (`core/discord/leader.py`), and only the holder runs APScheduler (`archive_ended_tournaments` hourly at :05, `purge_finished` for the email outbox and `purge_expired` for codes and links at :35), the email outbox drain, and the Discord gateway. Production migrates in the `Procfile` before starting.

## Tests

Conventions, fixtures and helpers are in `.claude/rules/backend-tests.md`, which loads when you open a test file.

### Running

- Command: `cd backend && uv run python -u -m pytest <paths> -q`. Background shells start at the repo root, hence the `cd`. Never pipe through `tail` or `head`: the pipe holds output until pytest exits, so a live run looks dead.
- While iterating, run the files your change touches, once the change is done rather than after each step. Run the full suite once before you push. Most files take seconds (`test_forms.py`, the largest, about 20); the full suite takes about 7 minutes, or about 3.5 split into five `pytest` runs at once, each with `TEST_DATABASE_URL` set to its own empty `*_test` database. CI runs it again with Ruff and ty on every backend PR.
- Run anything longer than a single test in the background and wait for the completion notification instead of polling. Never report tests as passing before the results arrive.
- Only one run at a time can use the `nexus_test` database; a second run exits immediately.

### Writing

- A test has to be able to catch a plausible bug. Before writing one, name the mistake it would catch; if there isn't one, don't write it.
- A bug fix comes with a test that fails without the fix.
- For new or changed behavior, test what the code decides: each permission gate, isolation between tournaments, validation the route adds itself, and each branch of its logic. Skip what the framework already guarantees (Pydantic types and required fields, routing, plain persistence) and anything another test already exercises.
- Search the test file first. Add a case to an existing test or a `parametrize` row rather than a near-copy, and assert several facts about one scenario in one test rather than repeating its setup across many.
- Assert what callers can observe (status, response body, stored rows), not internals, so a refactor that keeps behavior doesn't break tests.
- When behavior changes or is removed, update or delete its tests in the same change. Don't keep tests whose only job is to show a removed route, field or shape is gone.
- In a test file you touch, delete tests that duplicate another or can't fail for any plausible bug, and list the deletions in the PR.
