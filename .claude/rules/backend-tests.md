---
paths:
  - "backend/tests/**"
---

# Backend tests

- Tests use real Postgres (`TEST_DATABASE_URL`, default `nexus_test`). The schema is built once per run from `Base.metadata.create_all`, not migrations.
- Each test runs inside a transaction that's rolled back at teardown (the `db` fixture), so no cleanup is needed.
- The layout mirrors `app/`: `tests/api/` follows `app/api/routes/`, `tests/core/` follows `app/core/`, and `tests/services/` follows `app/services/`. Put a new test next to its siblings.
- Fixtures in `tests/conftest.py`:
  - `admin_user` is a site admin, so it bypasses permission checks.
  - `td_user` + `td_tournament`: a tournament owned by `td_user`, with `DEFAULT_ROLES` applied and the Tournament Director role held tournament-wide.
  - `other_user` + `other_tournament` are for cross-tenant isolation tests.
  - `client` and `login(client, email, password)`. `client` expires the session after every request, as production starts each request with a fresh one, so flush or commit setup before making a request.
  - `event_factory`, `event_category_factory`.
- Helpers in `tests/conftest.py`:
  - `grant_role(db, tournament, user, "Role Label", track_id=None)` creates a `TournamentTrackAssignment`, tournament-wide unless `track_id` is given.
  - `form_response(db, form, user_id)` returns an unsaved `FormResponse` to a tournament form from that user's membership in its tournament.
  - `primary_track_id(db, tournament_id)` returns a track to attach events and shifts to.
  - `future_date(month, day)` / `FUTURE_YEAR`. Never hardcode dates; tournament creation rejects past dates.
  - `TOURNAMENT_REQUIRED_FIELDS` is the minimal create payload.
  - `end_on_local_day(db, tournament, timezone, days_ago)` moves a tournament to `timezone` with its last day `days_ago` days before today there.
  - `pin_utc_hour(monkeypatch, hour)` pins "now" to that UTC hour today, for tests where a zone's date has to differ from UTC's.
- Email is stubbed by the autouse `mock_send_email`, which patches `app.services.email_service._send`, the outbox drain's only call to SES. `client` runs the drain after every request, so a route's emails reach the mock before the test sees the response; `emailed_code()` reads the last one, and `sent_emails(mock_send_email)` lists each one's (recipient, subject). A raise from the mock goes through the drain's error handling: a `ClientError` with code `MessageRejected` fails the email at once, other errors retry it later. To test the queue itself, call `hold_emails()` (a fixture) after signing in, then `deliver_emails(db)`. A second `TestClient` needs the same delivery hook (`c.event_hooks["response"].append(lambda _: deliver_emails(db))`). Keep `_send` the only path to SES; a bypassed mock doesn't fail tests, it sends real email.
- Discord is off under pytest. The `discord_on` fixture turns it on with dev-shaped settings, and points background builds at the test session. Two autouse fixtures keep tests off Discord: `mock_discord_http` patches `app.services.discord.oauth._request` and fails any OAuth call a test hasn't stubbed through `side_effect`, and `mock_discord_rest` replaces the bot's REST client with the in-memory server in `tests/discord_fake.py`. Add a guild to it with `mock_discord_rest.add_guild(...)`. As a backstop, `tests/conftest.py` makes the real REST client refuse every call for the whole session, so no test can reach Discord even after `monkeypatch.undo()`. Sign interaction requests with `DISCORD_TEST_KEY`.
- Test behavior through the API (`client`) where a route exists; reserve `tests/core/` for logic with no route of its own or with many edge cases.
