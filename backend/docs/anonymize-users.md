# Anonymizing a prod copy

`app/db/anonymize_users.py` scrubs contact details, other sensitive fields and passwords from a database restored from prod. A test environment or local database can then run on real tournament data without being able to email, text, or log in as real people.

```bat
cd backend
set "DATABASE_URL=<copy's URL>"
set "APP_ENV=preview"
uv run python -m app.db.anonymize_users --keep "<your-email>"
```

It refuses to run unless `APP_ENV` is `development` or `preview`.

## What it changes

| Column | Becomes |
| --- | --- |
| `user_emails.email` | `user<id>@nexus.dev` for the primary, `user<id>-<email id>@nexus.dev` for the others |
| `users.phone` | `555-<id, zero-padded to 7>`. Blank phones stay blank. |
| `users.date_of_birth` | `2000-01-01`. Blank ones stay blank. |
| `users.parent_consent_at`, `users.age_locked_at` | `NULL`, since either would still show who is a minor. An account locked for being under 13 keeps its `locked` status. |
| `users.pronouns` | `NULL` |
| `users.dietary_restriction` | `None`, the answer for no restriction. Blank ones stay blank. |
| `users.hashed_password` | the hash of `--password` (default `test1234`). `NULL` for invited accounts, which have no password until someone signs up. |
| `membership_people` (guests and pending members) | `email` becomes the matching account's scrubbed email, or `guest<id>@nexus.dev` without one. `phone` becomes `556-<id, zero-padded to 7>`. `pronouns` and `dietary_restriction` change as on `users`. |
| `tournament_memberships.notes` | `NULL`, for everyone, since these are staff's private notes |
| `tournament_requests` | `note` becomes `Note removed` and `decline_reason` becomes `Reason removed`, for everyone. Requests that weren't declined keep a blank reason. |
| `audit_log_entries.actor_email` | the actor's scrubbed email, or `NULL` if their account is gone |
| `audit_log_entries.extra_data` | emails are replaced with the scrubbed one, or `unknown@nexus.dev` if it matches nobody. Old and new phones, pronouns, dietary restrictions, and form answers become `null`. The note and decline reason of a tournament request change as on `tournament_requests`. |
| `form_answers` | answers to import questions that fill phone, pronouns or dietary restriction are deleted. Typed answers (text and Other) to questions asking for a name, phone or birthday become `Name removed`, `555-0000000` or `2000-01-01`. In every other typed answer, phone numbers and the full names of users, guests and pending members are replaced the same way. Emails in any answer are replaced as above. |
| `sessions`, `verification_tokens`, `email_codes`, `email_suppressions`, `email_outbox`, `user_audit_entries` | truncated |
| `oauth_identities`, `discord_guild_links` and the Discord tables under it | truncated |

Names on profiles, the rest of the profile, other form answers and every id are left as they are.

- **Everyone with a birthday becomes over 21**, so to test the 18+ and 21+ flags, edit a few birthdays on the copy. They're filled in rather than cleared because a blank one makes the profile incomplete.
- **Name, phone and birthday questions** are recognized by words in their label or key, such as "full name", "emergency contact", "cell" or "date of birth". The patterns are at the top of the script; add to them if a form words it differently.
- **Ids are never changed.** Track, shift, event and role ids are embedded in form field keys (`availability_7`, `lunch_7_veg`), field configs, answer values, display configs, export presets and form prerequisites. Scrubbing in place keeps them all valid. Remapping ids would mean rewriting them inside JSON, and a missed one fails silently.
- **`nexus.dev`** matches the dev seed accounts and is unregistered, so an email sent from the copy bounces. Don't use `.test`: Pydantic's `EmailStr` rejects special-use TLDs, so every response containing a user email would fail validation.
- **Sessions, codes and tokens are truncated** because prod sessions mean nothing on the copy, an unused password-reset token would let someone set a password there, and pending email codes hold real addresses and password hashes.

## Flags

| Flag | Default | What it does |
| --- | --- | --- |
| `--password PW` | `test1234` | Password every scrubbed user gets |
| `--keep EMAIL` | none | Leave these accounts untouched, such as your own admin login. Repeatable or comma-separated. |
| `--dry-run` | off | Print counts, then roll back |
| `--force` | off | Run outside `development`/`preview`. There's no reason to use it. |

Afterwards, log in as `user<id>@nexus.dev` / `test1234`. For an invited account, sign up with its `user<id>@nexus.dev` email instead.

## Dump prod

Both guides below start from this dump. Commands are for Windows Command Prompt, typed or pasted at the prompt (not saved in a `.bat` file). In bash, use `export NAME='value'` for `set "NAME=value"`, `$NAME` for `%NAME%`, and `unset NAME` for `set "NAME="`. Run them all from `backend/`, where `.gitignore` covers `*.dump`, and keep using the same terminal so `%DUMP%` and `%DATABASE_URL%` stay set. Only the tunnels get their own terminal. Replace each `<placeholder>` but keep the quotes around it, or Command Prompt acts on characters like `<` and `&`.

The Railway CLI tunnels to the Postgres service over SSH, so prod doesn't need a public URL.

1. **Set up the CLI.** Install the [Railway CLI](https://docs.railway.com/cli), then log in, link this directory to the project, and register an SSH key if you haven't (the tunnel uses your system `ssh`):
   ```bat
   railway login
   railway link
   railway ssh keys add
   ```
2. **Check the Postgres tools.** `pg_dump` and `pg_restore` must be the same major version as Railway's server, or newer.
   ```bat
   pg_dump --version
   ```
   If Command Prompt can't find it, add the install to this terminal's path, with your version number:
   ```bat
   set "PATH=C:\Program Files\PostgreSQL\18\bin;%PATH%"
   ```
3. **Open a tunnel to prod** in its own terminal. Replace `Postgres` and `production` if the service or environment is named differently (`railway service list`, `railway environment list`).
   ```bat
   railway connect Postgres --environment production --tunnel-only --port 55432
   ```
   It prints the connection details, including a full connection URL, and stays open until Ctrl+C. `--port` fixes the local port, and 55432 avoids the local Docker database on 5432.
4. **Dump prod,** using the connection URL the tunnel printed. This is read-only.
   ```bat
   for /f %i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "DUMP=prod-backup-%i.dump"
   pg_dump "<PROD_TUNNEL_URL>" -Fc --no-owner --no-acl -f "%DUMP%"
   ```
   The first line names the file with the current time, like `prod-backup-20261201-012118.dump`.
5. **Close the prod tunnel** with Ctrl+C, so nothing after this can reach prod.

## Restore to a Railway test environment

Keep the test backend stopped until the last step, so real emails and live sessions never sit in a running app.

1. **Stop the test backend service** in Railway, so it neither holds connections nor migrates mid-restore.
2. **Open a tunnel to the test environment** in its own terminal, on a different port from prod's:
   ```bat
   railway connect Postgres --environment "<test-environment>" --tunnel-only --port 55433
   ```
3. **Wipe and restore the test database.** This is irreversible. Through a tunnel the host is your own machine for either database, so check the environment in the tunnel command and that the URL's port is 55433.
   ```bat
   set "DATABASE_URL=<TEST_TUNNEL_URL>"
   psql "%DATABASE_URL%" -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
   pg_restore -d "%DATABASE_URL%" --no-owner --no-acl --single-transaction --exit-on-error "%DUMP%"
   ```
   Drop the schema instead of using `pg_restore --clean`, which only drops what's in the dump. Tables added by the branch would survive and collide with its next migration.
4. **Migrate, then scrub.** Real environment variables override `.env`, so this goes through the tunnel, not to the local database.
   ```bat
   set "APP_ENV=preview"
   uv run alembic upgrade head
   uv run python -m app.db.anonymize_users --keep "<your-email>" --dry-run
   uv run python -m app.db.anonymize_users --keep "<your-email>"
   ```
5. **Close the test tunnel** and start the test backend.
6. **Clean up.** The dump is full prod PII, so delete it and never commit it. Clearing the variables stops later commands in this terminal from using the copy.
   ```bat
   del "%DUMP%"
   set "DATABASE_URL="
   set "APP_ENV="
   ```

## Restore to a new local database

This makes a separate database in the local Docker Postgres, so your usual dev database is left alone.

1. **Start Postgres** if it isn't running: `docker compose up -d`.
2. **Get the local URL.** Print the one this checkout uses:
   ```bat
   findstr /b "DATABASE_URL=" .env
   ```
   It looks like `postgresql://nexus:nexus@127.0.0.1:5432/nexus`: user, password, host, port, then the database name. The user, password and port come from `docker-compose.yaml` and are the same in every worktree; only the name differs. The new database's URL is the same with the name swapped for `nexus_prod_copy`. Note the current line, to switch back later.
3. **Create the database and restore into it.**
   ```bat
   set "DATABASE_URL=postgresql://nexus:nexus@127.0.0.1:5432/nexus_prod_copy"
   psql "postgresql://nexus:nexus@127.0.0.1:5432/postgres" -c "CREATE DATABASE nexus_prod_copy"
   pg_restore --section=pre-data --no-owner --no-acl -f - "%DUMP%" | findstr /v /c:"SET (pg_attver=" | psql "%DATABASE_URL%" -q --single-transaction -v ON_ERROR_STOP=1
   pg_restore -d "%DATABASE_URL%" --section=data --section=post-data --no-owner --no-acl --single-transaction --exit-on-error "%DUMP%"
   ```
   The tables are restored first, without their `pg_attver` settings. Prod's Postgres (17.12) adds that internal option to some columns, and an older local Postgres rejects it with `unrecognized parameter "pg_attver"`. Only the table definitions are filtered, never the data.

   If it already exists from last time, run the same `psql` command with `DROP DATABASE nexus_prod_copy` first.
4. **Migrate, then scrub.**
   ```bat
   set "APP_ENV=development"
   uv run alembic upgrade head
   uv run python -m app.db.anonymize_users --keep "<your-email>" --dry-run
   uv run python -m app.db.anonymize_users --keep "<your-email>"
   ```
5. **Point the backend at it.** Set `DATABASE_URL` in `backend/.env` to the new URL and restart the dev server. Do this only after scrubbing, so the app never runs on real emails. The post-checkout hook sets the line back to the worktree's own database whenever you switch branches, so check it if the prod data disappears.
6. **Clean up.** The dump is full prod PII, so delete it and never commit it. Clearing the variables stops later commands in this terminal from using the copy.
   ```bat
   del "%DUMP%"
   set "DATABASE_URL="
   set "APP_ENV="
   ```

## What it doesn't cover

- **Other details typed into form answers** survive, such as a dietary restriction, an address, or a nickname or first name on its own. So does a birthday typed into a question that doesn't ask for one.
- **Linked Google Sheets** stay linked on import forms, so running an import again on the copy can bring real data back.
- **Names on profiles** and in the audit log are kept so the roster stays readable. If the copy will be shared beyond the team, this script isn't enough.
