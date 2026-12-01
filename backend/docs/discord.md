# Discord integration

NEXUS links tournament Discord servers to tracks and keeps their roles and channels in step with NEXUS. The bot is called **lobot**, always lowercase, in everything users see. This note records how it works and why; the public user guide lives in `docs/`.

## Principles

- **NEXUS is the source of truth.** The Discord code writes only its own `discord_*` tables, plus `oauth_identities` when someone links an account. No slash command or button changes NEXUS data.
- **The bot is part of the backend.** There's no separate service: one deploy.
- **The bot never sends DMs, and never kicks or bans.** Users see ephemeral replies, the `#verify` message, and the NEXUS Discord settings page. Ineligible members are stripped back to the gate, never removed.
- **Sync keeps people and objects right; `/reset` keeps configuration right.** The automatic sync never changes how anything is configured, so it can run constantly without fighting admins. See "Sync versus reset".

## Moving parts

- **Interactions endpoint**, `POST /discord/interactions/`: Discord sends slash commands and button clicks here, straight to the backend's public URL, not through the Vercel proxy. It's registered without `api_key_dependency`; an async dependency verifies the Ed25519 signature over the raw body before parsing (Discord signs exact bytes, and it deliberately sends bad signatures, removing the endpoint if one is accepted), then refuses a signed timestamp more than 5 minutes from the server clock, so a captured request can't be replayed. The route itself is a sync `def`.
- **Gateway connection**: one discord.py client keeps lobot online and receives server events. Only the leader process runs it. discord.py reconnects a dropped connection itself but not a failed login, so after any other failure `Gateway` starts a new client, backing off up to 5 minutes; only a rejected token or a missing intent keeps lobot offline. The sweep doesn't wait for the gateway.
- **REST**: every bot call goes through `DiscordRest` (`services/discord/rest.py`), built on discord.py's `HTTPClient`, which waits out rate limits and retries. It's given no `max_ratelimit_timeout`: discord.py checks that against a bucket's reset time even when requests remain, and role creates report a 691-second reset on every call, so it refused every second role. Instead a request that takes over 15 minutes, waits included, raises `DiscordWaitTooLong`, so a build fails resumably and a sync backs off rather than holding the server for hours. Channel renames are the exception: Discord allows two per channel per 10 minutes, so they go through a second client with `max_ratelimit_timeout` at its 30-second minimum (`RENAME_WAIT`), which raises `RateLimited` instead of sleeping. A refused rename is skipped (`SetUpChannel` sends the name on its own, after any move or overwrites), the rest of the plan runs, and `execute` writes a structure mark due when Discord allows it (`mark_structure_later`, dated after the claim so the running sync doesn't settle it, and never later than a mark already due). The sync's warning, and the reply to `/setup` or `/reset`, say when the renames will finish. The settings page's preview and Confirm read the server with a 10-second limit instead (`READ_TIMEOUT_SECONDS`, a 504), since someone is waiting on them and discord.py waits out rate limits without a word. A request cut off mid-flight may still have created its object; the next build or sync adopts it (see "Sync versus reset"). Discord rate-limits each server separately, so the sync runs servers side by side and a long wait in one server doesn't delay the others. Each change lobot makes is logged in one line at INFO (method, path, and any names, never nicknames, message text, or permission bits), and each refused call other than a 404 at WARNING; reads aren't logged.
- **The leader** (`core/discord/leader.py`): every process tries `pg_try_advisory_lock` on its own connection, outside the request pool. The holder runs the gateway, the sync drain, the sweep, and APScheduler (so `archive_ended_tournaments` runs once, not once per worker). It checks its connection every 30 seconds and competes again if it drops. That connection sets `idle_session_timeout` to 2 minutes, so if it dies silently, Postgres ends the orphaned session and frees the lock instead of holding it until its TCP keepalive fires hours later. This covers uvicorn workers, Railway replicas, and rolling deploys; it would break under PgBouncer in transaction-pooling mode, which isn't in use. A moment with two leaders is harmless because every handler and reconcile is idempotent.

| Path | Contents |
|---|---|
| `app/api/routes/discord/` | `interactions.py` (the endpoint), `guilds.py` (install flow, per-track settings, build) |
| `app/api/routes/oauth.py` | Account-link start and callback, next to Google's |
| `app/services/discord/` | Discord protocol only: the gateway client, REST, OAuth, signatures, command definitions, permission bits. Never imports `app.models`. |
| `app/core/discord/` | NEXUS logic: `layout.py` (pure), `build.py`, `reconcile.py`, `drain.py`, `marks.py`, `eligibility.py`, `interactions.py`, `events.py`, `sweep.py`, `leader.py`, `links.py`, `previews.py` |
| `app/models/discord.py` | The Discord tables, imported from `app/models/__init__.py` so Alembic, `init_db`, and the tests always register them. Relationships point only from Discord models to NEXUS models. |

## Configuration and Discord applications

- **Feature switch:** Discord is on only when `DISCORD_BOT_TOKEN` is set and pytest isn't running (`discord_enabled()`). Off, the Discord routes return 404 and nothing connects, except the account-link start, which answers 503 with a message the Connect buttons show. Preview deploys leave it off.
- **Settings:** `DISCORD_APPLICATION_ID`, `DISCORD_PUBLIC_KEY`, `DISCORD_BOT_TOKEN`, `DISCORD_CLIENT_SECRET`, `DISCORD_DEV_GUILD_ID`, and `OAUTH_STATE_SECRET` (shared with Google; production refuses the default).
- **`DISCORD_DEV_GUILD_ID` is dev only.** Set, slash commands register on that one server, where they update instantly; blank, they're global, which is what production needs. Set in production, the commands would exist in one server and nowhere else, so production startup refuses it (`main.py`, next to the `OAUTH_STATE_SECRET` check).
- **Applications:** production's is named `lobot` (the application name is the bot's name in servers); each developer makes their own, `lobot-dev`, with a test server. Applications belong to a Discord **Team** whose members all have 2FA: Discord blocks a bot's moderation actions, Administrator included, in servers requiring 2FA unless the owner has it.
- **Portal settings:** Server Members intent on (the client asks for it, and Discord refuses a connection asking for an intent the portal hasn't enabled; `GET /guilds/{id}/members` needs it too). Requires OAuth2 Code Grant on, so the bot can only be added through "Add to Discord". Public Bot on, so TDs can install it.
- **URLs:** both OAuth redirect URIs are frontend proxy URLs built from `FRONTEND_URL` (`discord_link_redirect_uri()` and `discord_install_redirect_uri()` in `core/oauth.py`), so the session cookie stays first-party, registered without a trailing slash (Next.js redirects proxy paths ending in `/`; the proxy adds it back). The interactions URL points at the backend directly and keeps its trailing slash. Dev uses a stable tunnel (an ngrok account's free dev domain) for the interactions URL; CONTRIBUTING's "Discord dev setup" has the steps.

## Account linking

- Discord OAuth with scope `identify` links accounts; it never signs anyone in. The access token is used once, in the callback, and never stored. The link is an `oauth_identities` row with `provider='discord'` and the Discord user id in `provider_account_id`.
- One Discord account per NEXUS account and the reverse, both unique constraints. Relinking the account you already have succeeds and refreshes the stored username.
- A new link emails the account owner (`send_discord_linked_notice`), as linking Google does: a stolen session could otherwise attach an attacker's Discord, which keeps the victim's roles and staff channels after they sign out everywhere. Relinking sends nothing.
- Linking and unlinking need a code entered in the last 10 minutes (`require_recent_code`), since a link hands out the account's Discord roles, Administrator included for a TD. So `POST /auth/oauth/discord/start/` returns the Discord URL as JSON instead of redirecting, and the frontend runs it through `useStepUp` before navigating. Unlinking needs no password, since Discord can't sign in, and emails the owner (`send_discord_unlinked_notice`).
- `/connect/discord` is where lobot's link buttons point: it signs you in if needed, asks for a code if the session needs one, then goes to Discord.

## Servers and tracks

- **One server per track and one track per server** (`track_id` and `guild_id` are unique on `discord_guild_links`).
- **The server's owner must be a linked, active NEXUS user with `manage_tournament` in the tournament.** That matches what `manage_tournament` already means in Discord (Administrator). Anyone with `manage_discord` can run the install, and the server owner can differ from the installer. Ownership is checked only at install; later ownership changes don't unlink.
- **The install is a full OAuth code grant** with scopes `bot applications.commands identify` and `permissions=8` (Administrator). `identify` is there only because Discord includes the `guild` object in the token response only in a full code grant. The callback trusts that `guild` (with its `owner_id`), never the redirect's `guild_id`, which Discord documents as a hint.
- **Administrator** is needed because a bot can only set overwrite bits and role permissions it holds itself, and the build sets many. Role hierarchy still applies.
- **A refused install makes lobot leave at once,** inside the callback, before redirecting, so a quick retry finds lobot gone (otherwise Discord's next token response can lack `guild`, since the bot wasn't added). A failed leave falls back to a `leave:<guild_id>` notification to the leader. lobot never leaves a server another track's live link holds; a refused re-add to a server whose link is marked removed leaves too.
- **Installing builds nothing**; nothing syncs until the first build.
- **Unlinking** deletes the link (and its managed-id maps and marks) and sends the leave notification in the same transaction. Roles and channels stay. Re-adding adopts them by name.
- **Servers with no live link** (none, or one marked removed): the 15-minute sweep makes lobot leave any it joined over an hour ago. The hour covers installs in progress. A queued leave is skipped only if the server has a live link again.

| State | Behavior |
|---|---|
| Tournament archived | No sync; builds refused; commands reply "This tournament is archived." Unlinking still works, so lobot can be removed after the tournament ends. Unarchiving writes a full mark. |
| Track pending deletion | Same, "This track is being deleted." Cancelling the deletion writes a full mark. |
| Track purged | The link cascades away; the sweep makes lobot leave. |
| lobot removed from the server | `bot_removed_at` set, no sync; builds refused; commands reply "lobot was removed from this server." "Add to Discord" again clears it and writes a full mark. Its authorize URL passes `guild_id` and `disable_guild_select=true`, so Discord's picker offers only the linked server. A sync, build, or preview that gets Unknown Guild (10004) sets it too (`mark_removed`), which catches a removal or deleted server the gateway missed while it was down. |

## Permissions and tiers

- `manage_discord` gates Add to Discord, the Discord settings, building, `/setup`, `/reset`, `/delete-archived`, and `/sync`. The default template gives it to Tournament Director, Volunteer Coordinator, and Test Coordinator. In Discord, the linked NEXUS account must also be active (not deactivated or locked); `has_permission` doesn't check that, so the commands and Verify do.
- **Admin tier:** NEXUS roles with `manage_tournament` (and the Tournament Owner role) get Administrator in Discord.
- **Staff tier:** roles with `manage_discord` but not `manage_tournament` get the staff permission set (`STAFF_PERMISSIONS` in `services/discord/permissions.py`) and see every channel. Left out on purpose: Administrator, Manage Server, Manage Roles (staff can't hand-edit managed roles or channel permissions, so they can't fight the sync), Manage Nicknames (the sync would revert any rename), Manage Webhooks (webhooks can impersonate anyone), Ban Members, and Manage Expressions.
- **A role's tier is stored** (`discord_managed_roles.tier`) as set at creation or the last `/reset`, and the sync reads that, not NEXUS's current permissions. Otherwise a role whose NEXUS permissions changed would gain access to new channels but not old ones. Permission and tier changes reach Discord only through `/reset`.

## Eligibility (the gate)

A Discord member is eligible in a server linked to track T when their account is linked to an **active** NEXUS user (not deactivated or locked) who either owns the tournament, or holds any assignment on T or any tournament-wide one. The tournament mustn't be archived and T mustn't be pending deletion. Bots are never touched, and site admins get no special treatment. `desired_members` in `eligibility.py` computes this, with each member's nickname, for a whole server in a few batched queries.

## Roles

| Role | Permissions | Holders |
|---|---|---|
| Tournament Owner | Administrator | The tournament's owner; follows ownership transfers |
| One per NEXUS role, named by its label | By tier | Holders on T or tournament-wide |
| One per event on T, `Circuit Lab C` | None | Event and event-plus-shift assignments on T; zone rows never give event roles |
| Verified | View Channels | Every eligible member |

- Built order, directly below lobot's own role and above any unmanaged roles below it: Tournament Owner, NEXUS roles by rank, event roles alphabetically, Verified. Later roles go where Discord puts them; only `/reset` reorders.
- New roles get no color. Admin-tier NEXUS roles are created hoisted (their own group in the member list). Color, hoist, icon, and mentionable are never reset.
- Member roles change one role per call (`PUT`/`DELETE …/members/{u}/roles/{r}`), never a full role-list `PATCH`, which would race admins' own role changes and has unclear behavior for Discord-managed roles.
- **Hierarchy:** Discord allows equal positions and ranks ties by id (lower id higher), so every hierarchy check ranks by (position, id). A managed role at or above lobot's is skipped: builds warn, scoped resets refuse, and the sync records a warning (`last_sync_warning`, shown in yellow, not as a failure) naming every managed role above lobot, whether or not one needed a change, while syncing everything else. Only a structure or full sync replaces that warning; a member sync, which sees a few members' roles, sets one only when none is stored. Discord doesn't renumber roles on create, so a new server can report every role at one position ([discord-api-docs#1778](https://github.com/discord/discord-api-docs/issues/1778)). `OrderRoles` therefore asserts every role's position in one request, as the client does on a drag: Discord accepts any numbers, the bot's own role and roles above it included, as long as nothing from the top down to the bot's role changes rank, and refuses anything else with 50013 (as a 400).

## Nicknames

- An eligible member's nickname is their NEXUS name as "First L." (`nickname()` in `layout.py`): whitespace collapsed, the last name's initial, cut to Discord's 32 characters. No first name means no managed nickname; the email is never used.
- The member reconcile sets it alongside roles, so verifying, joining, and linking set it within seconds, and the sweep reverts a hand edit within 15 minutes. A quiet server costs nothing: member objects already carry `nick`, and the eligibility query reads names in one more query.
- Ineligible and unlinked members are left alone, so someone sent back to the gate keeps the last nickname lobot gave them.
- Skipped: the server owner, whom no bot can rename, and anyone holding a role at or above lobot's. Neither counts as a warning.
- A nickname Discord refuses (a 4xx, which the server's AutoMod can cause by blocking a word in member names) is logged and skipped, not a sync failure: names are user input, and one bad one mustn't stall the server. It's tried again at each sync.
- Nothing listens for nickname changes. With the member cache off, discord.py drops `GUILD_MEMBER_UPDATE` without dispatching anything, and the event fires on every role change, lobot's own included. Since ordinary members can't change their nickname, the only edits left to revert are admins' and holders of unmanaged roles that grant Change Nickname.

## Channels

- **Gate:** at the first build `@everyone` loses View Channels and Change Nickname at the server level; Verified grants View Channels back. `#verify` sits at the top: `@everyone` can read but not post, Verified is denied View (so verified members don't see it), and staff are allowed. lobot posts one message there with a Verify button and link buttons to `/connect/discord` and the volunteer guide in `docs/`. With no saved message (after unlinking and adding lobot back, or a send that timed out after Discord posted it), it first looks through the channel's latest 50 messages and reuses its own newest Verify message instead of posting another, editing it only if its text or buttons differ.
- **Event channels:** one per event on T, named by slugging its name with division, trimmed to 100 characters. With division merge on, events sharing a catalog event and a place (unplaced counts as one place) share a channel named from the catalog name plus the divisions run together, `#circuit-lab-bc`. Custom events never merge. Overwrites: `@everyone` denied, each covered event's role allowed, staff allowed.
- **Categories** come from the link's grouping setting, which picks each event's place: its building, its zone, its catalog event's category (Earth & Space Science and the rest), or its format (`TournamentEvent.format`: "Build Events", "Hybrid Events", "Test Events"). Every place gets a category even with no events in it: each building tagged to T, each zone on T, every catalog category, or all three formats. Events without a place (no building or zone, a custom event under event category, no format) go in "Other Events", or "Events" if nothing on T is placed. Discord refuses a category's 51st channel, counting unmanaged ones, so a place's channels overflow into "Name (2)" and on (keys `building:5:2`). A managed category that leaves the layout is deleted once nothing is left in it; one still holding an admin's channel stops being managed instead.
- **Placement reads the server.** `load_snapshot` computes the layout from NEXUS alone; every plan (build, reset, scoped reset, sync) then refits it with `fit_to_server`, which tells `compute_layout` where channels sit now (`Occupancy`). A channel already in one of its place's categories stays there; the rest fill the first category with room, alphabetically. A channel elsewhere is placed again but still holds its old slot, so the moves fit in any order. A category the build would adopt by name counts as managed, so its existing channels count too. Room is counted conservatively, so regrouping can leave a sparse "(2)" category; it isn't merged back later.
- **A #general for each place,** first in the place's first category (key `general:building:5`), with an event channel's overwrites for every event in the place: anyone who sees one of the place's event channels sees it. It takes one of that category's 50 slots. "Other Events" and "Events" get none. On adoption, a `#general` is taken only from inside its own category, and any channel name several unmanaged channels share is matched within its category, so Discord's default `#general` still goes to Volunteers.
- **Fixed channels:** every server also gets Information (`#announcements`, `#useful-links`) and Volunteers (`#general`, `#random`), `FIXED_CATEGORIES` and `FIXED_CHANNELS` in `layout.py`. Their keys are fixed (`information`, `general`), and each channel gets its category's overwrites, so Discord shows them synced. They're created, adopted, reset, and recreated like any managed channel; Discord's default `#general` is adopted into Volunteers with its history.
- **Information is read-only except to staff:** `@everyone` is denied posting (`POSTING`: Send Messages, Send Messages in Threads, and creating threads), and a staff role's overwrite there adds posting to the usual View plus Read History (`staff_allow()`), so only staff and Administrator post. Reactions stay allowed.
- **Volunteers carries only the staff overwrite.** Members see it through Verified and post through `@everyone`'s server-level defaults, which lobot never changes.
- **Order:** lobot's categories sit below the server's own, Information and Volunteers first, then the event categories, then the Archived ones. That leaves Discord's default categories at the top, where they're easy to delete.
- **Identity is the set of event ids a channel covers** (its key, `event:12,13`); categories use `building:5`, `zone:3`, `category:2`, `format:build`, or `other`. Names are display only. When the set changes, as when a division joins or leaves a merged group or merge is switched, each layout channel takes over the managed channel covering the same events or, failing that, the one sharing most of them, then with the fewest other events (`match_event_channels`), so it keeps its history; managed channels left over are archived. Every pairing is weighed at once and ties go to the lowest event id, so merging keeps the lowest event's channel and splitting gives it back to that event.
- **Staff visibility:** a staff role with no overwrite at all on a channel gets View plus Read History (plus posting in Information), on managed and unmanaged channels alike, the one thing lobot writes on channels it doesn't manage. An explicit deny hides a channel from staff and is left alone (a managed channel's deny is undone only by `/reset`). Removing the overwrite entirely counts as no choice, so the allow comes back. Allow beats deny across roles, so this works over `@everyone`'s deny.
- **Archived:** a channel whose events are all gone moves to an "Archived" category (created on first need), takes Archived's overwrites (`@everyone` denied, staff allowed, so only staff and Administrator still see it; overwrites for unmanaged roles and members stay), and stops being managed. Archived categories are adopted by name when lobot is added back (`plan_archived_categories`), so they stay last. Channels archived in a run go after those already there, so Archived lists the newest at the bottom; lobot doesn't otherwise order it. Archived overflows like event categories, into "Archived (2)" and on (`archive_actions`): the first is `archived_category_id` on the link, the rest are managed category rows keyed `archived:2` and on. A deleted one is remade the next time a channel is archived, and lobot's Archived categories are ordered last, in sequence.

## Build, `/setup`, and `/reset`

- **One planner.** `build.py` reads both sides (NEXUS's layout from `layout.py`, the server's live state) and returns a list of actions. `plan_server` is shared by the first build, `/reset`, and the sync's structure step, which differ only in what they may change (see "Sync versus reset"). The preview describes that list. Confirm plans again and runs only if the new plan's digest (`Plan.digest`, the preview's items and warnings, order-blind) matches the one signed into the token; otherwise it changes nothing and reports `PLAN_CHANGED` only to whoever confirmed, so what runs is exactly what was previewed. A stale Confirm isn't a build: the settings route claims the build (refusing at once if one is running, rather than reading the server behind its rate limits), compares plans, and on a mismatch or a failed read answers with an error and puts the link's previous build status back (`release_build`); `run_build` does the same if the plan changes after that check. A failure no build could clear is never recorded. Action targets are keys, resolved when they run, so an action can use an object created earlier in the same run.
- **Resumable:** every Discord id is saved the moment its object exists, so a crashed or redeployed build resumes when run again.
- **Every plan** creates what's missing (in a category with room; see "Placement reads the server"), renames managed roles, channels, and categories to NEXUS's names, moves channels into their categories and puts them in order, archives channels whose events are gone, deletes roles whose NEXUS role or event is gone, adds back a managed role's missing overwrite on a managed channel, and fills staff gaps.
- **The first build** also sets the gate and orders roles, and adopts an unmanaged object whenever exactly one matches by name, setting it up as a create would and sending only what differs, so re-adding lobot doesn't rewrite its old roles and channels.
- **Reset** also restores managed roles' permissions, tier, and order; managed channels' `@everyone` and managed-role overwrites (overwrites for unmanaged roles and members are kept); and the gate. Topic, slowmode, colors, icons, and hoist are never touched.
- **Scoped reset** (`/reset role:` or `channel:`): only that object, never creating, archiving, or reordering. Unmanaged targets are refused, and a channel whose key left the layout points to `/sync`, which moves or archives it.
- **`/delete-archived`:** deletes the tracked Archived categories and every channel in them, unmanaged ones included, children first (`plan_delete_archived`, a build with `Target("archived", 0)`, so it shares the preview, Confirm, digest, and build claim). Deleting `archived` clears `archived_category_id`; the next archive creates a fresh one. No Archived category blocks it.
- **Checks before anything changes:** lobot must hold Administrator, and the result must stay within 250 roles and 500 channels (categories count); either failing blocks Confirm.
- **Confirmation:** both entry points preview first. Confirm carries a signed token (`previews.py`, HMAC with `OAUTH_STATE_SECRET`, compact enough for a button's 100-character `custom_id`) naming the link, the build kind, who asked, and the plan's digest; it expires after 10 minutes, and Confirm re-checks `manage_discord`. The Discord preview lists blockers and warnings first, as the settings page does, then up to 10 items a heading, within Discord's 2,000-character limit, and links to the full list in NEXUS and to the staff guide's section on building or resetting.
- **One build per server, across processes:** `claim_build` sets `last_build_status='running'`; a running build refreshes `last_build_at` every 30 seconds from a task (`kept_alive`) that runs from the claim to the end, reading the server included, so it stays claimed while a request waits out a rate limit, and one silent for 2 minutes is treated as interrupted and can be started again. The sync's structure step holds `sync_started_at` the same way, refreshing and releasing it only while it still holds the value it last wrote (`SyncClaim`), so a sync that lost its claim can't clear another's. Together they mean a build and the sync never plan from the same snapshot (both would create a missing role): the sync waits while a build runs, and a build is refused while the sync is changing the server. Status and errors land on the link.

## Sync versus reset

| | Sync (automatic; `/sync` runs it now) | `/reset` (preview and Confirm) |
|---|---|---|
| Who holds which managed roles, and members' nicknames | Yes | Runs a sync afterwards |
| Missing managed roles, channels, categories, `#verify` and its message | Recreated | Yes |
| Managed role names | Renamed back | Yes |
| Roles whose NEXUS role or event is gone | Deleted | Yes |
| Channels whose events are all gone | Archived | Yes |
| Channel and category names, which category each channel is in, channel order, merge and grouping settings | Put back to NEXUS's layout | Yes |
| Missing staff overwrites, and managed-role overwrites removed entirely | Added | Yes |
| Event roles on event channels and `#general`, as events move or merge | Added and removed | Yes |
| Role permissions, tier, order | No | Yes |
| Managed channels' `@everyone` and managed-role overwrites | No | Yes |
| Unmanaged-role and member overwrites, topics, slowmode, colors | Never | Never |

**The sync adopts only what's already configured.** Where it would create a missing managed object, it adopts instead the one unmanaged object with the same name and type if that already looks as the create would make it: a role with the same permissions, below lobot; a channel or category in the same place with the same `@everyone` and managed-role overwrites. Adopting changes nothing in Discord, so it doesn't break the rule above. This catches an object Discord made for a create that timed out, and an admin's exact replacement. Anything that differs gets a fresh object and is left alone; the build's broader adoption, which rewrites what it adopts, happens only behind a preview. A missing role is never created while an unmanaged role with its name sits above lobot, as after unlinking and adding lobot back, where lobot's new role lands below its old ones: the build and the sync both warn instead, and the sync adopts it once lobot's role is above it.

**`/setup` builds a server once.** On a built server it replies that the server is already built (`ALREADY_BUILT`), and so does the settings route, which offers Reset to defaults instead; the sync keeps a built server in step, and `/reset` puts configuration back. An interrupted first build can still be run again, since `built_at` is set only when one succeeds.

What happens to a Discord admin's edits ("kept" means it's left as the admin set it):

| Admin edit in Discord | Sync | `/reset` |
|---|---|---|
| Adds or removes a managed role on a member, Verified included | Reverted | Reverted |
| Changes an eligible member's nickname | Reverted | Reverted |
| Renames a managed role | Renamed back | Renamed back |
| Deletes a managed role, channel, category, or `#verify` and its message | Recreated | Recreated |
| Changes a managed role's permissions or position | Kept | Restored |
| Changes a managed role's color, hoist, icon, or mentionable | Kept | Kept |
| Renames, moves, or reorders a managed channel or category | Put back | Put back |
| Edits a managed channel's `@everyone` or managed-role overwrites | Kept | Restored |
| Denies a staff role View on a channel | Kept | Restored to allow on managed channels; kept on others |
| Removes a staff role, or Verified on `#verify`, from a channel's overwrites entirely | Re-added | Restored |
| Gives `@everyone` View Channels or Change Nickname at the server level | Kept | Removed again |
| Edits a managed channel's topic, slowmode, or other settings; adds overwrites for unmanaged roles or members | Kept | Kept |
| Creates or edits unmanaged roles or channels, assigns unmanaged roles, or edits an archived channel | Kept (a new channel gets the staff overwrite) | Kept |

**The layout always follows NEXUS.** Changing division merge or category grouping, moving an event between rooms or buildings, editing buildings or zones, or changing an event's format or catalog category reaches Discord within seconds, through a structure mark. lobot treats where channels sit, what they're called, and their order as NEXUS's, so a hand edit to those is put back; configuration (permissions and overwrites) is the admins' until a reset.

## Marks and the drain

- **Marks** (`discord_sync_marks`): `member` (one server, one Discord user), `structure` (roles, channels, staff overwrites), or `full` (structure plus every member). One row per (link, kind, user); writing again re-arms it and moves `created_at` forward.
- **Written in the same transaction as the NEXUS change**, with `pg_notify('discord_sync')`, by the helpers in `marks.py`. Cascades write no marks, so routes query affected members before deleting. In routes whose commit maps an `IntegrityError` to 409, the marking goes inside the `try`: its queries autoflush the write, which is where a duplicate fails.

| Write | Marks |
|---|---|
| Assignment create, update, delete, placements (one mark per member for the whole edit); zone assignments; role grants | member, in the row's track's server; tournament-wide rows in every server |
| Membership deleted: removed, left, or age disclosure declined | member, every server |
| Role created or renamed | structure, every server |
| Role deleted; event deleted or removed from a track | structure, plus member for former holders, queried first |
| Event created, renamed (a catalog rename too, for events without their own name), or its format or tracks change (shifts on another track add that track) | structure, every server |
| Catalog category created, renamed, or deleted; a catalog event moved to another category | structure, every server grouped by event category |
| Zone deleted, or its track made non-primary; track default-role reassign | member for the rows that cascade or move |
| Discord link and unlink; account deletion, deactivation, admin status change; a name change that changes the nickname (profile edit or Sheets import, `mark_if_renamed`) | member for the account in every server where the user counts (tracks they hold roles on, plus tournaments where they hold a tournament-wide role or are the owner), member lists never scanned |
| Ownership transferred | member, old and new owner, every server |
| Unarchive; track deletion cancelled; lobot added back | full |
| Building created, renamed, retagged, or deleted; a room's floor changed or a room deleted; an event's placement changed | structure, every server |
| Zone created, renamed, its rules changed, or deleted; track made non-primary | structure, that track's server |
| Discord layout settings changed | structure, that server |
| A role's permissions (and so its tier) | Nothing; tiers change on `/reset` |

- **The drain** (`drain.py`, leader only) wakes on `LISTEN discord_sync`, acting on each notification as it arrives, or every 5 seconds. It claims due marks with `FOR UPDATE SKIP LOCKED` and a 10-minute lease, so a leader that dies mid-reconcile leaves them to be retried. Each server syncs in its own task, at most `MAX_SERVERS` (5) at once, and a server already syncing keeps its new marks until it finishes, so a sync outliving its lease is never claimed again by the same leader. During a leadership handover `claim_sync` stops two leaders from changing one server's roles and channels at once. Success deletes only marks created before the claim, so a change made during a reconcile is kept. Failure backs off exponentially up to an hour and records `last_sync_error`. One member's failure doesn't stop the others: the sync finishes every member, then fails with the last error, except that `DiscordWaitTooLong` stops it at once. A full mark settles the server's other marks, except a due one it didn't claim: dated before the claim (`created_at` is when the row was written), it committed after it, possibly after the sync read NEXUS.
- **Database work in async code always goes through `asyncio.to_thread`,** never on the event loop.
- **The sweep** writes a full mark for every syncing server every 15 minutes, which reverts hand edits to members' roles and nicknames, and catches anything missed. For a quiet 300-member server that's a handful of Discord calls and no writes. A server that already has a full mark, such as one backing off after failures, keeps it: rewriting a mark resets its backoff, which only real NEXUS changes should do.

## Gateway events

The client asks only for the `guilds` and `members` intents, with no member cache and no chunking, so messages, presence, and voice never arrive. Handlers write marks only:

| Event | Mark |
|---|---|
| Member joins (not a bot) | member, so a linked, eligible member is verified before clicking anything |
| Managed role deleted | full (recreate it, then give it back) |
| Managed channel or category deleted | structure |
| Channel created; a staff role's overwrite removed entirely | structure |
| A role's position changes | structure, so the warning about managed roles above lobot shows or clears within seconds |
| Bot removed; server renamed | sets `bot_removed_at`; updates `guild_name` |

lobot sees its own changes too; repeated marks merge, so a build's channel creates add one no-op structure reconcile afterwards. The gateway is a convenience: the sweep and the Verify button cover anything missed during a deploy.

## Interactions

- Replies are ephemeral and work only in servers. Anything slower than Discord's 3 seconds is deferred and finished by editing the reply through the interaction token, which lasts 15 minutes and is never logged.
- **Commands** are registered by the leader at startup with a bulk overwrite, only when the definitions changed (Discord allows 200 creates per server per day). `/sync`, `/setup`, `/reset`, and `/delete-archived` set `default_member_permissions` to Manage Channels to hide them from ordinary members; the NEXUS `manage_discord` check is the real gate.

| Command | Does |
|---|---|
| `/link` | A link button to `/connect/discord` |
| `/whoami` | Your linked NEXUS name, roles on this track and tournament-wide, and event assignments with shift times, counting only what eligibility counts (an inactive account shows none) |
| `/sync` | Writes a full mark and replies with the last sync's failure or warning |
| `/setup` | Preview, Confirm, then `build(reset=False)`; refused once the server is built |
| `/reset [role] [channel]` | Preview, Confirm, then a full or scoped reset |

- **The Verify button** (`custom_id` `nexus:verify:<Verified role id>`): already holding Verified, per the click payload, is answered without a database query; then a 10-second per-worker cooldown; then unlinked (instructions and the link button), inactive account ("isn't active"), ineligible ("doesn't have a role or assignment in …", no kick), or eligible (a member mark, "You're verified").
- `/link` and `/whoami` work for unverified members in `#verify` because slash commands need Use Application Commands, which `@everyone` keeps and which is separate from Send Messages.

## Discord behavior this relies on

Checked on 2026-10-16 against Discord's developer docs and the discord.py 2.7.1 source. ⚠️ marks what Discord doesn't document.

- **Overwrites:** `@everyone`'s overwrite applies first, then all of a member's role overwrites combined (deny, then allow, so allow beats deny across roles), then the member's own. Administrator and the server owner skip overwrites entirely.
- **A bot can only allow or deny overwrite bits, and give role permissions, that it holds itself,** and can only assign, edit, or reorder roles below its own highest role, or rename members whose highest role is below it. Nobody can rename the server owner.
- **Pin Messages (bit 51) and Bypass Slowmode (bit 52)** were split out of Manage Messages in August 2025, and pinning has required Pin Messages since February 2026, so the staff set lists both.
- **2FA:** Kick, Ban, Administrator, Manage Channels, Manage Messages, Manage Roles, Manage Webhooks, and Manage Threads require the bot's owner to have 2FA in servers with server-wide 2FA.
- **Limits:** 50 channels per category, whoever made them (a create or move past that is a 400, code 50035); channel names 1 to 100 characters. ⚠️ 250 roles and 500 channels per server come from error codes 30005 and 30013 as listed by discord.js, not from Discord's docs; roles from other integrations count toward the 250.
- **Bulk reorders:** `PATCH /guilds/{id}/roles` and `PATCH /guilds/{id}/channels` reorder many in one call, but at most one channel per call may change `parent_id`, so moves between categories are one call each.
- **Members list:** `GET /guilds/{id}/members` returns up to 1,000 per call and requires the Server Members intent in the portal, whatever the gateway asks for.
- **Interaction delivery:** with an endpoint URL set, interactions come only over HTTP, never the gateway. Tokens last 15 minutes, and edits through them don't count against the bot's global rate limit. ⚠️ Link buttons in ephemeral replies aren't documented, but work.
- **Global commands** update by read-repair: a stale command refreshes when someone runs it.
- **Install:** the token response carries `guild` only in a full code grant with a scope beyond `bot` and `applications.commands`. ⚠️ The docs don't say whether the bot joins at Authorize or at the code exchange; leaving in the callback and the sweep's one-hour grace cover both.
- **Gateway:** 1,000 identifies per 24 hours, resumes excluded. Closing with code 1000 or 1001 shows the bot offline at once; other disconnects leave it shown online until the session times out.
- **discord.py:** `Client.start()` installs no signal handlers or logging (only `run()` does), so it runs as a task on uvicorn's loop. With `MemberCacheFlags.none()` and chunking off, `on_member_join` still fires. Its HTTP client waits out 429s per bucket. Its gateway reconnect loop logs every dropped connection at ERROR with a traceback of network internals before retrying; `QuietReconnects` (`main.py`) turns that one message into a WARNING line naming the error. With `max_ratelimit_timeout` set, `Ratelimit.acquire` raises `RateLimited` before sending whenever the bucket's reset is further off than the timeout, without looking at `Remaining`.
- **Role creates:** ⚠️ `POST /guilds/{id}/roles` answers with `X-RateLimit-Limit: 250` and `X-RateLimit-Reset-After: 691.2` on every call, a fresh server included (checked 2026-10-22). Discord doesn't document this bucket.
- **Channel edits:** `PATCH /channels/{id}` answers `X-RateLimit-Limit: 10` and `X-RateLimit-Reset-After: 10` (checked 2026-11-30), well under `RENAME_WAIT`, so the rename client never refuses one in advance. The two-renames-per-10-minutes limit doesn't show in those headers: it arrives only as a 429 whose `retry_after` runs to the end of the window, with requests still left in the bucket.

## Tests

- `tests/discord_fake.py` is an in-memory Discord server with `DiscordRest`'s interface, installed by the autouse `mock_discord_rest`, which refuses a category's 51st channel as Discord does; `mock_discord_http` stubs Discord's OAuth endpoints. As a backstop, `tests/conftest.py` makes the real REST client refuse every call for the whole session, so no test can reach Discord even after `monkeypatch.undo()`.
- `discord_on` turns the feature on with dev-shaped settings; `DISCORD_TEST_KEY` signs interaction requests.
- `layout.py` has pure unit tests; the build and sync tests run against real NEXUS data and the fake server.

## Deferred

Zone roles and zone channels (categorizing by zone is supported), the `guilds.join` scope, and an email when someone is removed from a tournament.
