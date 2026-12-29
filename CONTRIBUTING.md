# Contributing to NEXUS

## Local setup

**Requirements:** [uv](https://docs.astral.sh/uv/getting-started/installation/) (installs the Python version pinned in `backend/.python-version`), Node with pnpm, and [Docker Desktop](https://www.docker.com/products/docker-desktop/). Google Sheets features also need a Google service account credentials file.

### 1. Database

From `backend/`:

```bash
docker-compose up -d
```

This starts Postgres 17, the version production runs, on `localhost:5432` with database, user and password all `nexus`. On first boot it also creates the `nexus_test` database the test suite uses. Any Postgres GUI works for inspecting it ([TablePlus](https://tableplus.com/)'s free tier is plenty).

**Upgrading from Postgres 16:** the database now lives in a new `pg17_data` volume, so stop the old container with `docker-compose down` before `docker-compose up -d`. Dev data is reseeded on startup; run `bash scripts/setup-worktree-db.sh` in each worktree to recreate its database. Your old data stays in the `backend_postgres_data` volume; once you no longer need it, remove it with `docker volume rm backend_postgres_data`.

### 2. Backend

From `backend/`:

```bash
uv sync
cp .env.example .env
uv run uvicorn app.main:app --reload
```

In development, startup runs `alembic upgrade head` and seeds these accounts:

- `admin@nexus.dev` / `admin1234`: site admin
- `user1@nexus.dev` through `user15@nexus.dev` / `user1234`: regular users, with no tournaments

Signing in also asks for a 6-digit code emailed to the account. Outside production, email to `@nexus.dev` is never sent: the full email, code included, is logged instead, in the backend console in development and in the preview logs.

API docs are at [localhost:8000/docs](http://localhost:8000/docs) (Swagger) and [localhost:8000/reference](http://localhost:8000/reference) (Scalar). Both are served only when `APP_ENV` is `development` or `preview`. Production serves only the spec at `/openapi.json`, which the docs site renders.

Email (sign-in and sign-up codes, password reset, invites) is sent through Amazon SES and needs `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; `.env.example` lists the other SES settings. Without the keys, development logs each email, including its links and codes, instead of sending it. The seeded accounts don't need it.

Add dependencies with `uv add <pkg>`, or `uv add --dev <pkg>` for dev-only tools. Commit `pyproject.toml` and `uv.lock` together, and never edit either one's versions by hand.

### Google sign-in (optional)

Leave the `GOOGLE_OAUTH_*` variables blank and the button reports that Google sign-in isn't available. To try it, create a Web-application OAuth client (scopes `openid email profile`) and register a redirect URI of `FRONTEND_URL` followed by `/api/proxy/auth/oauth/google/callback`, with no trailing slash:

- `http://localhost:3000/api/proxy/auth/oauth/google/callback`
- `https://nexus.socalscioly.org/api/proxy/auth/oauth/google/callback`

Set `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, and `OAUTH_STATE_SECRET` (`python -c "import secrets; print(secrets.token_urlsafe(48))"`). Production refuses to start with it blank or on the dev default. Google sign-in still asks for the code emailed to the account, and connecting or disconnecting Google in Settings → Security asks for a fresh one. While the client's consent screen is in Testing, only the Google accounts listed as test users can sign in.

### 3. Frontend

From `frontend/`:

```bash
pnpm install
pnpm dev
```

No `.env.local` is needed. The browser talks to the Next.js route `/api/proxy`, which forwards to the backend and attaches `API_KEY` as the `X-API-Key` header. Set `API_URL` in `frontend/.env.local` to target a backend on another port or URL. Both are server-only variables. Leave `API_KEY` unset in both apps locally: the backend skips the check in development when its own `API_KEY` is empty. To run the backend with `APP_ENV=preview`, set the same `API_KEY` in both; preview refuses to start without one.

### 4. Running both from the root

After the steps above, the root `package.json` has shortcuts for day-to-day work. Run `pnpm install` once at the root to get them.

- `pnpm bootstrap`: installs the root, frontend, and backend dependencies (`pnpm install` at the root and in `frontend/`, then `uv sync` in `backend/`).
- `pnpm db`: starts the Postgres container (`docker compose up -d` with `backend/docker-compose.yaml`).
- `pnpm dev`: runs the frontend and backend dev servers in one terminal, with each line prefixed `[WEB]` or `[API]`. The backend starts once the frontend is listening, so their startup output doesn't interleave. Ctrl+C stops both, and if either one exits, the other is stopped too.
- `pnpm preview`: builds the frontend, then runs the production frontend (`next start`) and the backend without `--reload`, to check the app as it runs when deployed. Stop `pnpm dev` first, since the build writes to `frontend/.next`.

Both commands use ports 3000 and 8000 and fail straight away if either is taken, rather than moving to another port.

The root scripts don't replace `pnpm dev` in `frontend/` or `uvicorn` in `backend/`; run those separately when you want each server in its own terminal.

### 5. Git hooks

Run once per clone, from the repo root:

```bash
git config core.hooksPath .githooks
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

- **pre-commit** lints and formats staged backend files with Ruff, applying safe fixes, then type-checks the staged backend with [ty](https://docs.astral.sh/ty/). CI runs the same checks. To run them by hand from `backend/`: `uv run ruff check --fix`, `uv run ruff format` and `uv run ty check`. In VS Code, install the recommended ty and Ruff extensions; `.vscode/settings.json` points both at the versions in `backend/.venv` and makes Ruff the Python formatter. The ty extension replaces Pylance's language server. For staged frontend files it runs [Biome](https://biomejs.dev/) through lint-staged, which formats and applies safe fixes without touching unstaged changes.
- **post-checkout** gives each git worktree its own database (`scripts/setup-worktree-db.sh`), so branches with different migrations don't collide. The main checkout keeps the default `nexus` database. If the backend reports that its database doesn't exist (for example after `docker compose down -v`), run `bash scripts/setup-worktree-db.sh` to recreate it.

### 6. Discord dev setup (optional)

Discord is off unless `DISCORD_BOT_TOKEN` is set, and always off under pytest. While it's off, the Discord routes return 404 and lobot, NEXUS's Discord bot, never connects. Each developer uses their own Discord application and test server.

**Get `backend/.env` ready.** If your `.env` predates Discord, copy the `DISCORD_*` block from `.env.example` into it. The two redirect URIs come filled in; the steps below say where each other value goes.

**Create the application** in the [Discord Developer Portal](https://discord.com/developers/applications):

1. Turn on 2FA for your Discord account (User Settings → My Account). Under Teams, join or create the NEXUS team, and make sure every member has 2FA on. Discord blocks a bot's moderation actions (Administrator included) in servers that require 2FA unless its owner has it, so apps are owned by the team.
2. Create an application owned by the team, named `lobot-dev`. The application name is the bot's name in Discord; production's is `lobot`.
3. **General Information:** paste the Application ID into `DISCORD_APPLICATION_ID` and the Public Key into `DISCORD_PUBLIC_KEY`. Leave the Interactions Endpoint URL empty for now; see the tunnel step below.
4. **Bot:**
   - Reset the token and paste it into `DISCORD_BOT_TOKEN`.
   - Under Privileged Gateway Intents, turn on **Server Members Intent** and save. NEXUS needs it to see members join and to read a server's member list when it syncs roles, so lobot asks for it when it connects. Discord refuses a connection that asks for an intent the portal hasn't enabled, so without it lobot stays offline and the backend logs "Turn on the Server Members intent".
   - Keep **Public Bot** on.
   - Turn on **Requires OAuth2 Code Grant**, so lobot can only be added through "Add to Discord" in NEXUS. Turn it off for a moment if you ever need to add lobot with a plain invite link.
5. **OAuth2:** paste the Client Secret into `DISCORD_CLIENT_SECRET`. Add these two redirects, exactly as written and without a trailing slash. NEXUS builds them from `FRONTEND_URL`, so with a different frontend URL, swap in its origin.
   - `http://localhost:3000/api/proxy/auth/oauth/discord/callback` (account linking)
   - `http://localhost:3000/api/proxy/discord/install/callback` (Add to Discord)

**Create a test server** in Discord. Turn on Developer Mode (User Settings → Advanced), then right-click the server, choose Copy Server ID, and paste it into `DISCORD_DEV_GUILD_ID`. Slash commands then register on that server only, where changes to them show up instantly; with it blank they register globally, in every server lobot is in, and can take a while to update.

> **`DISCORD_DEV_GUILD_ID` is for development only. Never set it in production or preview.** With it set, the commands exist in that one server and nowhere else. Switching it on a dev app between a server and blank leaves the server's copies behind, so each command shows twice there until they're cleared.

Restart the backend after editing `.env`. Account linking then works at [localhost:3000/connect/discord](http://localhost:3000/connect/discord) and under Settings → Security.

**Tunnel the interactions endpoint.** Discord sends slash commands and button clicks straight to the backend, so it needs a public HTTPS URL that doesn't change between runs. Every ngrok account, free included, comes with one permanent [dev domain](https://ngrok.com/docs/gateway/domains) on `ngrok-free.dev`, and the agent uses it by default:

```bash
ngrok http 8000
```

With the backend running and Discord on, set the application's Interactions Endpoint URL to `https://<your-dev-domain>.ngrok-free.dev/discord/interactions/`, with the trailing slash. Discord checks the URL when you save, so the backend has to be up. OAuth redirects stay on `localhost:3000`, because they go through the browser.

### Tests

From `backend/`:

```bash
uv run pytest tests/api/test_forms.py   # one file
uv run pytest                           # everything (about 7 minutes)
```

Tests run against `nexus_test`, which one run uses at a time; a second run exits right away. To finish in about 3.5 minutes, split the test files into five runs at once, each with `TEST_DATABASE_URL` set to its own empty `*_test` database. Each test rolls back its own transaction, and Google APIs and email are mocked. CI runs Ruff, ty and the full suite on every PR that touches `backend/`.

The frontend has no test suite. Check UI changes by clicking through them in a browser, and run `pnpm check`, `pnpm lint:react` and `pnpm typecheck` from `frontend/` (`pnpm fix` applies Biome's safe fixes). In VS Code, the recommended Biome and ESLint extensions work with the repo root open; `.vscode/settings.json` points Biome at `frontend/node_modules`, so run `pnpm install` in `frontend/` first. CI runs the same checks on every PR that touches `frontend/`.

### Migrations

Every model change ships with a migration in the same PR. From `backend/`:

```bash
uv run alembic revision --autogenerate -m "description"
uv run alembic upgrade head
```

Read the generated file before committing; autogenerate misses some changes and gets others wrong. Never edit or delete a migration that has been pushed, because preview databases may already be on it. Add a new revision instead, or an `alembic merge` revision when two branches both added one.

---

## Workflow

1. **Open an issue first** with the Bug report or Feature/task template. Scope and approach get settled there.
2. **Branch off `main`** and link the branch to the issue (the issue's Development sidebar), so merging the PR closes it.
3. **Open a PR into `main`.** Nothing is committed to `main` directly.
4. **Get an approval from the other maintainer** before merging, every time.

### Branch names

- `feat/short-description`: new functionality
- `fix/short-description`: bug fix
- `refactor/short-description`: no behavior change
- `docs/short-description`: docs only

### Commit messages

[Conventional Commits](https://www.conventionalcommits.org/), on one line with no body: `type(scope): summary`. The scope is optional and names the area (`forms`, `tracks`, `db`, `ui`). Don't repeat it in the summary.

```
feat(forms): add branching validation for single and multi select
fix(db): enable pool_pre_ping to survive Railway's idle connection drops
feat(api)!: rename /tournaments/{id}/members to /memberships
```

semantic-release reads the types on `main` to pick the next version, so choose the type by what the change does for users. A fix labeled `chore` never ships in a release.

| Type | Use for | Version bump |
|---|---|---|
| `feat` | New user-facing functionality | minor |
| `fix` | Bug fix | patch |
| `perf` | Performance improvement | patch |
| `refactor` | Code change with no behavior change | none |
| `docs` | Docs only | none |
| `style` | Formatting only | none |
| `test` | Tests only | none |
| `build` | Dependencies, build tooling, release config | none |
| `ci` | GitHub Actions workflows | none |
| `chore` | Anything else that doesn't ship | none |

Mark a breaking change with `!` after the type or scope (`feat!:`, `fix(api)!:`). It bumps the major version.

### Pull requests

`.github/pull_request_template.md` fills in the description, and its comments explain each section. In short:

- One line per bullet, and don't hard-wrap lines. GitHub wraps them.
- Lead with what changed. Give a reason only when the change looks wrong without one.
- Describe migrations by what they do to the data, with the revision hash in trailing parens. Start any bullet that drops rows or columns with **Destroys data:**.
- Delete sections that don't apply instead of writing "N/A".

Before requesting review, make sure that:

- tests pass,
- every model change has a migration,
- and you've clicked through any UI change in a browser.

---

## Releases

Versions follow SemVer and are computed by semantic-release from the commits since the last tag. Nothing is released on merge, and versions are never bumped by hand.

- Every release during the pilot year carries a flat `-beta` suffix (`v1.4.0-beta` → `v1.5.0-beta`), set by `tagFormat` in `.releaserc.json`.
- The release commit (`chore(release)`) writes the version to `backend/VERSION`, which the API reports, and `frontend/package.json`.
- The GitHub release lists the commits. The hand-written release notes in `docs/release-notes/` are for the people using NEXUS. No `CHANGELOG.md` is kept.

### Cutting a release

**1. Preview the next tag** from an up-to-date `main`:

```bash
GITHUB_TOKEN=$(gh auth token) npx \
  -p node@24 \
  -p semantic-release@25 \
  -p @semantic-release/exec@7 \
  -p @semantic-release/git@11 \
  -p conventional-changelog-conventionalcommits@9 \
  semantic-release --dry-run --no-ci
```

**2. Write the release notes** for that tag, in plain language for tournament directors and volunteers:

```bash
cp .github/RELEASE_NOTES_TEMPLATE.mdx docs/release-notes/<tag>.mdx
```

Use one page per release; if the page for the pending tag already exists, add to it. Merge it into `main`, then preview again, because a `feat` or `fix` merged in between changes the tag.

**3. Run the Release workflow:**

```bash
gh workflow run release.yml
```

It tags the release, publishes the GitHub release with a link to the notes page, and syncs the docs site.

---

## Docs site content

`docs/` holds the NEXUS pages of the docs site ([docs.ethanshih.com](https://docs.ethanshih.com)), under `/nexus`. It syncs on every push to `main` that touches `docs/`, and again at each release. The docs site owns the sidebar config (`meta.json`) and the release notes landing page.

- **Pages** are `.mdx` files. Every `.md` or `.mdx` file in `docs/` becomes a public page, so keep notes and READMEs out of it. `docs/temp/` is gitignored for private notes.
- **Images** go next to the page that uses them, imported relatively (`![Setup](./setup.png)`).
- **Videos** go in `docs/public/` and are referenced from the site root (`/nexus/demo.mp4`).
- **Release notes** go in `docs/release-notes/<tag>.mdx`. In the frontmatter, `title` is the tag, `description` is a one-line summary, and `date` is the release time in ISO 8601 with a UTC offset (`2026-09-15T14:30:00-07:00`). The site orders releases by `date`.

Design notes for developers live in `backend/docs/`, which is not synced.
