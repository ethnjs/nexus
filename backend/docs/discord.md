# Discord integration

NEXUS links tournament Discord servers to tracks and keeps their roles and channels in step with NEXUS. The bot is called **lobot**, always lowercase, in everything users see. This note records how it works and why; the user guides are `docs/staff-guides/discord.mdx` and `docs/volunteer-guides/discord.mdx`, and they hold the full table of which hand edits in Discord are kept or reverted.

## Principles

- **NEXUS is the source of truth.** The Discord code writes only its own `discord_*` tables, plus `oauth_identities` when someone links an account. No slash command or button changes NEXUS data.
- **The bot is part of the backend.** One deploy, no separate service.
- **The bot never sends DMs, and never kicks or bans.** Ineligible members are stripped back to the gate, never removed.
- **Sync keeps people and layout right; `/reset` keeps configuration right.** The automatic sync never changes permissions or overwrites, so it can run constantly without fighting admins. See "Sync versus reset".

## Moving parts

- **Interactions endpoint**, `POST /discord/interactions/`: Discord calls the backend's public URL directly, not through the Vercel proxy, so it takes no API key: `main.py` registers it with `include_public_router`, which puts its path in the `PUBLIC_PATHS` that `RequestGate` lets through (its body size is still capped). An async dependency verifies the Ed25519 signature over the raw body before parsing (Discord probes with bad signatures and removes the endpoint if one is accepted), then refuses a signed timestamp more than 5 minutes from the server clock. The route itself is a sync `def`.
- **Gateway connection:** one discord.py client keeps lobot online and receives server events, on the leader only. discord.py reconnects a dropped connection but not a failed login, so after any other failure `Gateway` starts a new client, backing off up to 5 minutes. Only a rejected token or a missing intent keeps lobot offline.
- **REST:** every bot call goes through `DiscordRest` (`services/discord/rest.py`), built on discord.py's `HTTPClient`, which waits out rate limits.
  - It sets no `max_ratelimit_timeout`: discord.py checks it against a bucket's reset time even when requests remain, and role creates report a 691-second reset on every call, so it refused every second role. A request that takes over 15 minutes, waits included, raises `DiscordWaitTooLong` instead, so a build fails resumably and a sync backs off.
  - Channel renames are the exception: Discord allows two per channel per 10 minutes, so they use a second client with the 30-second minimum timeout (`RENAME_WAIT`), which raises `RateLimited`. A refused rename is skipped, the rest of the plan runs, and `execute` writes a structure mark due when Discord allows it (`mark_structure_later`).
  - The settings page's preview and Confirm read the server with a 10-second limit (`READ_TIMEOUT_SECONDS`, a 504), since someone is waiting.
  - A request cut off mid-flight may still have created its object; the next build or sync adopts it.
  - Discord rate-limits each server separately, so the sync runs servers side by side.
  - Each change is logged at INFO (method, path, names; never nicknames, message text or permission bits), each refused call other than a 404 at WARNING.
- **The leader** (`core/discord/leader.py`): every process tries `pg_try_advisory_lock` on its own connection, outside the request pool. The holder runs the gateway, the sync drain, the sweep, and APScheduler (so `archive_ended_tournaments` runs once). It checks its connection every 30 seconds and competes again if it drops. That connection sets `idle_session_timeout` to 2 minutes so a silently dead connection frees the lock. This breaks under PgBouncer in transaction-pooling mode, which isn't in use. Two leaders for a moment is harmless because every handler is idempotent.

| Path | Contents |
|---|---|
| `app/api/routes/discord/` | `interactions.py` (the endpoint), `guilds.py` (install flow, per-track settings, build), `admin.py` (site admins' read-only list of lobot's servers and every link) |
| `app/api/routes/oauth.py` | Account-link start and callback, next to Google's |
| `app/services/discord/` | Discord protocol only: gateway client, REST, OAuth, signatures, command definitions, permission bits. Never imports `app.models`. |
| `app/core/discord/` | NEXUS logic: `layout.py` (pure), `build.py`, `reconcile.py`, `drain.py`, `marks.py`, `eligibility.py`, `interactions.py`, `help.py`, `events.py`, `sweep.py`, `leader.py`, `links.py`, `previews.py`, `guild_members.py` |
| `app/models/discord.py` | The Discord tables, imported from `app/models/__init__.py` so Alembic, `init_db`, and tests always register them. Relationships point only from Discord models to NEXUS models. |

## Configuration and Discord applications

- **Feature switch:** Discord is on only when `DISCORD_BOT_TOKEN` is set and pytest isn't running (`discord_enabled()`). Off, the Discord routes return 404 and nothing connects, except the account-link start, which answers 503 with a message the Connect buttons show. Preview deploys leave it off.
- **Settings:** `DISCORD_APPLICATION_ID`, `DISCORD_PUBLIC_KEY`, `DISCORD_BOT_TOKEN`, `DISCORD_CLIENT_SECRET`, `DISCORD_DEV_GUILD_ID`, and `OAUTH_STATE_SECRET` (shared with Google; production refuses it blank or at the default).
- **`DISCORD_DEV_GUILD_ID` is dev only.** Set, slash commands register on that one server and update instantly; blank, they're global. Production refuses it at startup (`require_deployed_settings` in `core/config.py`).
- **Applications:** production's is named `lobot`; each developer makes their own, `lobot-dev`, with a test server. Applications belong to a Discord **Team** whose members all have 2FA, because Discord blocks a bot's moderation actions in servers requiring 2FA unless the owner has it.
- **Portal settings:** Server Members intent on (the client asks for it and `GET /guilds/{id}/members` needs it), Requires OAuth2 Code Grant on (so the bot can only be added through "Add to Discord"), Public Bot on.
- **URLs:** both OAuth redirect URIs are frontend proxy URLs built from `FRONTEND_URL` (`core/oauth.py`), so the session cookie stays first-party, registered without a trailing slash (the proxy adds it back). The interactions URL points at the backend and keeps its trailing slash. CONTRIBUTING's "Discord dev setup" has the tunnel steps.

## Account linking

- Discord OAuth with scope `identify` links accounts; it never signs anyone in. The access token is used once in the callback and never stored. The link is an `oauth_identities` row with `provider='discord'` and the Discord user id in `provider_account_id`.
- One Discord account per NEXUS account and the reverse, both unique. Relinking the account you already have refreshes the stored username.
- A new link emails the owner (`send_discord_linked_notice`), as linking Google does: a stolen session could otherwise attach an attacker's Discord, which keeps the victim's roles and staff channels after they sign out everywhere. Unlinking emails too; relinking sends nothing.
- Linking and unlinking need a code entered in the last 10 minutes (`require_recent_code`), since a link hands out the account's Discord roles, Administrator included for a TD. So `POST /auth/oauth/discord/start/` returns the Discord URL as JSON, and the frontend runs it through `useStepUp` first. Unlinking needs no password, since Discord can't sign in.
- `/connect/discord` is where lobot's link buttons point: it signs you in if needed, asks for a code if needed, then goes to Discord.

## Servers and tracks

- **One server per track and one track per server** (`track_id` and `guild_id` are unique on `discord_guild_links`).
- **The server's owner must be a linked, active NEXUS user with `manage_tournament` in the tournament,** matching what that permission means in Discord (Administrator). Anyone with `manage_discord` can run the install. Ownership is checked only at install.
- **The install is a full OAuth code grant** with scopes `bot applications.commands identify` and `permissions=8`. `identify` is there only because Discord includes the `guild` object in the token response only in a full code grant. The callback trusts that `guild` (with its `owner_id`), never the redirect's `guild_id`, which Discord documents as a hint. Administrator is needed because a bot can only set overwrite bits and role permissions it holds.
- **A refused install makes lobot leave at once,** inside the callback, before redirecting, so a quick retry finds lobot gone (otherwise Discord's next token response can lack `guild`). A failed leave falls back to a `leave:<guild_id>` notification to the leader. lobot never leaves a server another track's live link holds.
- **Installing builds nothing;** nothing syncs until the first build.
- **Unlinking** deletes the link (and its managed-id maps and marks) and sends the leave notification in the same transaction. Roles and channels stay; re-adding adopts them by name.
- **Servers with no live link:** the 15-minute sweep makes lobot leave any it joined over an hour ago (the hour covers installs in progress).

| State | Behavior |
|---|---|
| Tournament archived | No sync; builds refused; commands reply "This tournament is archived." Unlinking still works. Unarchiving writes a full mark. |
| Track pending deletion | Same, "This track is being deleted." Cancelling the deletion writes a full mark. |
| Track purged | The link cascades away; the sweep makes lobot leave. |
| lobot removed from the server | `bot_removed_at` set, no sync; builds refused. "Add to Discord" again clears it and writes a full mark; its authorize URL passes `guild_id` and `disable_guild_select=true`. A sync, build, or preview that gets Unknown Guild (10004) sets it too (`mark_removed`), catching a removal the gateway missed. |

## Permissions and tiers

- `manage_discord` gates Add to Discord, the Discord settings, building, and every staff command. In Discord, the linked NEXUS account must also be active; `has_permission` doesn't check that, so the commands and Verify do.
- **Admin tier:** roles with `manage_tournament`, and the Tournament Owner role, get Administrator.
- **Staff tier:** roles with `manage_discord` but not `manage_tournament` get `STAFF_PERMISSIONS` (`services/discord/permissions.py`) and see every channel. Left out on purpose: Administrator, Manage Server, Manage Roles (staff can't hand-edit managed roles or channel permissions, so can't fight the sync), Manage Nicknames (the sync would revert any rename), Manage Webhooks (they can impersonate anyone), Ban Members, and Manage Expressions.
- **A role's tier is stored** (`discord_managed_roles.tier`) as set at creation or the last `/reset`, and the sync reads that, not NEXUS's current permissions. Otherwise a role whose permissions changed would gain access to new channels but not old ones. Permission changes reach Discord only through `/reset`.

## Eligibility (the gate)

A Discord member is eligible in a server linked to track T when their account is linked to an **active** NEXUS user who owns the tournament, or holds any assignment on T or any tournament-wide one through an accepted membership. A pending member (see `guests-and-pending-members.md`) is ineligible until they accept, so their account's name never reaches the server before staff may see it; accepting and joining by code write member marks. The tournament mustn't be archived and T mustn't be pending deletion. Bots are never touched, and site admins get no special treatment. `desired_members` in `eligibility.py` computes this, with each member's nickname, for a whole server in a few batched queries.

## Roles

| Role | Permissions | Holders |
|---|---|---|
| Tournament Owner | Administrator | The tournament's owner; follows ownership transfers |
| One per NEXUS role | By tier | Holders on T or tournament-wide |
| One per event on T, `Circuit Lab C` | None | Event and event-plus-shift assignments on T; zone rows never give event roles |
| Verified | View Channels | Every eligible member |

- Built order, directly below lobot's role: Tournament Owner, NEXUS roles by rank, event roles alphabetically, Verified. Later roles go where Discord puts them; only `/reset` reorders.
- New roles get no color. Admin-tier roles are created hoisted. Color, hoist, icon, and mentionable are never reset.
- Member roles change one role per call (`PUT`/`DELETE …/members/{u}/roles/{r}`), never a full role-list `PATCH`, which would race admins' own role changes.
- **Hierarchy:** Discord allows equal role positions and ranks ties by id (lower id higher), so every check ranks by (position, id). A managed role at or above lobot's is skipped: builds warn, scoped resets refuse, and the sync records `last_sync_warning` (yellow, not a failure) naming every managed role above lobot while syncing everything else. Only a structure or full sync replaces that warning; a member sync sets one only when none is stored.
- **New servers can report every role at one position** ([discord-api-docs#1778](https://github.com/discord/discord-api-docs/issues/1778)). `OrderRoles` therefore asserts every role's position in one request, as the client does on a drag. Discord accepts any numbers as long as nothing from the top down to the bot's role changes rank, and refuses anything else with 50013.

## Nicknames

- An eligible member's nickname is their NEXUS name as "First L." (`nickname()` in `layout.py`), cut to 32 characters. No first name means no managed nickname; the email is never used.
- The member reconcile sets it alongside roles, so verifying, joining, and linking set it within seconds, and the sweep reverts a hand edit within 15 minutes.
- Ineligible and unlinked members are left alone. The server owner, whom no bot can rename, and anyone holding a role at or above lobot's are skipped without a warning.
- A nickname Discord refuses (a 4xx, which AutoMod can cause by blocking a word) is logged and skipped, not a sync failure, and retried at each sync.
- Nothing listens for nickname changes: with the member cache off, discord.py drops `GUILD_MEMBER_UPDATE`, which also fires on every role change. Ordinary members can't change their nickname, so the only edits to revert are admins' and holders of unmanaged roles that grant Change Nickname.

## Channels

- **Gate:** at the first build `@everyone` loses View Channels and Change Nickname at the server level, and Verified grants View Channels back. `#verify` sits at the top: `@everyone` can read but not post, Verified is denied View, and staff are allowed. lobot posts one message there with a Verify button and link buttons to `/connect/discord` and the volunteer guide. With no saved message, it first looks through the channel's latest 50 messages and reuses its own newest Verify message instead of posting another. Every build and sync fetches the saved message and compares it with `verify_message()` (`_shows`: every field lobot sends, at every depth, ignoring fields Discord adds like component ids), editing it in place when it differs, so a text change in a release reaches existing servers.
- **Event channels:** one per event on T, named by slugging name and division, up to 100 characters. With division merge on, events sharing a catalog event and a place (unplaced counts as one) share a channel, `#circuit-lab-bc`. Custom events never merge. Overwrites: `@everyone` denied, each covered event's role allowed, staff allowed.
- **Categories** come from the link's grouping setting, which picks each event's place: its building, its zone, its catalog category, or its format (`TournamentEvent.format`). Every place gets a category even with no events: each building tagged to T, each zone on T, every catalog category, or all three formats. A building's category, and so its channel, takes its short name when it has one ("RH", `#rh`), as event locations do (`_building_place`). Events without a place go in "Other Events", or "Events" if nothing on T is placed. Discord refuses a category's 51st channel, counting unmanaged ones, so a place overflows into "Name (2)" and on (keys like `building:5:2`). A managed category that leaves the layout is deleted once empty; one still holding an admin's channel stops being managed instead.
- **Placement reads the server.** `load_snapshot` computes the layout from NEXUS alone; every plan then refits it with `fit_to_server`, which tells `compute_layout` where channels sit now (`Occupancy`). A channel already in one of its place's categories stays there; the rest fill the first category with room. Room is counted conservatively, so regrouping can leave a sparse "(2)" category that isn't merged back.
- **A channel for each place,** named for it (`#rh`), first in the place's first category (key `general:building:5`), with an event channel's overwrites for every event in the place. "Other Events" and "Events" get none. On adoption, a place's channel is taken only from inside its own category.
- **Fixed channels:** every server also gets Information (`#announcements`, `#useful-links`) and Volunteers (`#general`, `#help`, `#random`) (`FIXED_CATEGORIES` and `FIXED_CHANNELS` in `layout.py`), created, adopted, reset, and recreated like any managed channel. `#help` is a forum; see "Help forum". Information denies `@everyone` posting (`POSTING`) and a staff overwrite adds it back (`staff_allow()`), so only staff and Administrator post. Volunteers carries only the staff overwrite; members post through `@everyone`'s defaults. The exception is `#help`, whose own `@everyone` overwrite allows Send Messages in Threads and denies Send Messages, so members post only through lobot's form and reply in posts.
- **Order:** lobot's categories sit below the server's own, Information and Volunteers first, then event categories, then Archived, so Discord's default categories stay at the top where they're easy to delete.
- **Identity is the set of event ids a channel covers** (its key, `event:12,13`); categories use `building:5`, `zone:3`, `category:2`, `format:build`, or `other`. Names are display only. When the set changes, each layout channel takes over the managed channel covering the same events or, failing that, the one sharing most of them, then with the fewest others (`match_event_channels`), so it keeps its history; leftovers are archived. Every pairing is weighed at once and ties go to the lowest event id, so merging keeps the lowest event's channel and splitting gives it back.
- **Staff visibility:** a staff role with no overwrite at all on a channel gets View plus Read History (plus posting in Information), on managed and unmanaged channels alike, the one thing lobot writes on channels it doesn't manage. An explicit deny is left alone (on a managed channel, only `/reset` undoes it). Allow beats deny across roles, so this works over `@everyone`'s deny.
- **Archived:** a channel whose events are all gone moves to an "Archived" category (created on first need), takes its overwrites (`@everyone` denied, staff allowed; overwrites for unmanaged roles and members stay), and stops being managed. Newly archived channels go after those already there. It overflows into "Archived (2)" and on (`archive_actions`): the first is `archived_category_id` on the link, the rest are managed category rows keyed `archived:2`. Archived categories are adopted by name when lobot is added back (`plan_archived_categories`).

## Build, `/setup`, and `/reset`

- **One planner.** `build.py` reads both sides (the layout from `layout.py`, the server's live state) and returns a list of actions. `plan_server` is shared by the first build, `/reset`, and the sync's structure step, which differ only in what they may change. The preview describes that list. Confirm plans again and runs only if the new plan's digest (`Plan.digest`, order-blind) matches the one signed into the token; otherwise it changes nothing and reports `PLAN_CHANGED`. The settings route claims the build first, refusing at once if one is running, and on a mismatch puts the previous build status back (`release_build`). Action targets are keys, resolved when they run, so an action can use an object created earlier in the same run.
- **Resumable:** every Discord id is saved the moment its object exists, so a crashed or redeployed build resumes when run again.
- **Every plan** creates what's missing, renames managed objects to NEXUS's names, moves and orders channels, archives channels whose events are gone, deletes roles whose NEXUS role or event is gone, adds back a managed role's missing overwrite on a managed channel, and fills staff gaps.
- **The first build** also sets the gate and orders roles, and adopts an unmanaged object whenever exactly one matches by name, sending only what differs, so re-adding lobot doesn't rewrite its old roles and channels.
- **Reset** also restores managed roles' permissions, tier and order, managed channels' `@everyone` and managed-role overwrites, and the gate. Topic, slowmode, colors, icons, and hoist are never touched, except that an empty `#help` topic gets its guidelines and the `#help` pinned post's slowmode is kept at its maximum.
- **Scoped reset** (`/reset role:` or `channel:`): only that object, never creating, archiving, or reordering. Unmanaged targets are refused, and a channel whose key left the layout points to `/sync`.
- **`/delete-archived`:** deletes the tracked Archived categories and every channel in them, unmanaged ones included, children first (`plan_delete_archived`, a build with `Target("archived", 0)`, so it shares the preview, Confirm, digest and build claim). It clears `archived_category_id`.
- **Checks before anything changes:** lobot must hold Administrator, and the result must stay within 250 roles and 500 channels (categories count); either failing blocks Confirm.
- **Confirmation:** both entry points preview first. Confirm carries a signed token (`previews.py`, HMAC with `OAUTH_STATE_SECRET`, compact enough for a button's 100-character `custom_id`) naming the link, build kind, who asked, and the plan digest. It expires after 10 minutes, and Confirm re-checks `manage_discord`. The Discord preview lists blockers and warnings first, then up to 10 items a heading, within Discord's 2,000-character limit.
- **One build per server, across processes:** `claim_build` sets `last_build_status='running'`; a task (`kept_alive`) refreshes `last_build_at` every 30 seconds, reading the server included, and a build silent for 2 minutes is treated as interrupted. The sync's structure step holds `sync_started_at` the same way (`SyncClaim`). The sync waits while a build runs, and a build is refused while the sync is changing the server, so they never plan from the same snapshot.

## Sync versus reset

| | Sync (automatic; `/sync` runs it now) | `/reset` (preview and Confirm) |
|---|---|---|
| Who holds which managed roles, and members' nicknames | Yes | Runs a sync afterwards |
| Missing managed roles, channels, categories, `#verify` and its message, `#help`'s tags and pinned post | Recreated | Yes |
| `#verify`'s message and `#help`'s pinned post when they differ from what lobot sends | Edited; the pinned post is replaced | Yes |
| Managed role names; roles whose NEXUS role or event is gone | Renamed back; deleted | Yes |
| Channels whose events are all gone | Archived | Yes |
| Channel and category names, which category each channel is in, order, merge and grouping settings | Put back to NEXUS's layout | Yes |
| Missing staff overwrites, managed-role overwrites removed entirely, event roles on event channels as events move or merge | Added or removed | Yes |
| Role permissions, tier, order; managed channels' `@everyone` and managed-role overwrites | No | Yes |
| Unmanaged-role and member overwrites, topics, slowmode (except `#help`'s pinned post), colors | Never | Never |

**The layout always follows NEXUS,** so a hand edit to where channels sit, what they're called, or their order is put back within seconds of the next sync. Configuration (permissions and overwrites) is the admins' until a reset.

**The sync adopts only what's already configured.** Where it would create a missing managed object, it adopts instead the one unmanaged object with the same name and type if it already looks as the create would make it: a role with the same permissions, below lobot; a channel or category in the same place with the same `@everyone` and managed-role overwrites. Adopting changes nothing in Discord. This catches an object Discord made for a create that timed out, and an admin's exact replacement. The build's broader adoption, which rewrites what it adopts, happens only behind a preview. A missing role is never created while an unmanaged role with its name sits above lobot, as after unlinking and adding lobot back; the build and sync warn instead, and the sync adopts it once lobot's role is above it.

**`/setup` builds a server once.** On a built server it replies `ALREADY_BUILT`, and the settings route offers Reset to defaults instead. An interrupted first build can be run again, since `built_at` is set only on success.

## Marks and the drain

- **Marks** (`discord_sync_marks`): `member` (one server, one Discord user), `structure` (roles, channels, staff overwrites), or `full` (structure plus every member). One row per (link, kind, user); writing again re-arms it and moves `created_at` forward.
- **Written in the same transaction as the NEXUS change,** with `pg_notify('discord_sync')`, by the helpers in `marks.py`. Cascades write no marks, so routes query affected members before deleting. In routes whose commit maps an `IntegrityError` to 409, the marking goes inside the `try`: its queries autoflush the write, which is where a duplicate fails.

| Write | Marks |
|---|---|
| Assignments, placements, zone assignments, role grants | member, in the row's track's server; tournament-wide rows in every server |
| Membership removed, left, or age disclosure declined | member, every server |
| Role created or renamed; event created, renamed, or its format or tracks change; building, room or placement edits; catalog category changes | structure, every server (by event category for catalog category changes) |
| Role deleted; event deleted or removed from a track | structure, plus member for former holders, queried first |
| Zone created, renamed, rules changed, or deleted; track made non-primary; layout settings changed | structure, that track's server |
| Zone deleted or track default-role reassign | member for the rows that cascade or move |
| Discord link and unlink; account deletion, deactivation, admin status change; a name change that changes the nickname (`mark_if_renamed`) | member, in every server where the user counts, never scanning member lists |
| Ownership transferred | member, old and new owner, every server |
| Unarchive; track deletion cancelled; lobot added back | full |
| A role's permissions (and so its tier) | Nothing; tiers change on `/reset` |

- **The drain** (`drain.py`, leader only) wakes on `LISTEN discord_sync`, or every 5 seconds. It claims due marks with `FOR UPDATE SKIP LOCKED` and a 10-minute lease, so a leader that dies mid-reconcile leaves them to be retried. Each server syncs in its own task, at most `MAX_SERVERS` (5) at once, and a server already syncing keeps its new marks until it finishes. `claim_sync` stops two leaders from changing one server at once during a handover. Success deletes only marks created before the claim, so a change made during a reconcile is kept. Failure backs off exponentially up to an hour and records `last_sync_error`. One member's failure doesn't stop the others, except `DiscordWaitTooLong`, which stops the sync at once. A full mark settles the server's other marks except a due one it didn't claim.
- **Database work in async code always goes through `asyncio.to_thread`,** never on the event loop.
- **The sweep** writes a full mark for every syncing server every 15 minutes, which reverts hand edits to members' roles and nicknames and catches anything missed. A server that already has a full mark, such as one backing off, keeps it: rewriting a mark resets its backoff, which only real NEXUS changes should do.

## Who is in each server

`discord_guild_members` records every non-bot member of each linked server, with whether they hold Verified, so the roster can show each linked member as not joined, joined or verified per track server (the `discord_servers` field group, the `discord_server:<track_id>` columns and the `discord_server` filter). Only servers that are built with lobot still in them count: only they sync.

- A full sync replaces the server's rows from the member list it already reads, recording whether each member holds Verified after the sync changed their roles. A member whose sync fails is recorded with the roles they had.
- A member sync records that member, or deletes their row when Discord says they aren't in the server.
- A join records the member, not verified, and the member mark that follows verifies them. A leave (`on_raw_member_remove`, which fires without the member cache) deletes the row.
- Nothing reports role changes (see Nicknames), so a hand edit to Verified shows only after the next sync, which also reverts it.
- Unlinking deletes the rows with the link. A server lobot was removed from keeps its rows but drops off the roster until lobot is added back, whose full mark replaces them.

## Gateway events

The client asks only for the `guilds`, `members`, and `guild_messages` intents, with no member cache, no chunking, and no message cache (`max_messages=None`). The Message Content intent isn't needed, since nothing reads message text. Handlers write only marks and `discord_guild_members` rows, except the one that deletes messages in the guide post:

| Event | Mark |
|---|---|
| Member joins (not a bot) | member, so a linked, eligible member is verified before clicking anything; also records them in `discord_guild_members` |
| Member leaves (not a bot) | None; deletes their `discord_guild_members` row |
| Managed role deleted | full |
| Managed channel or category deleted; channel created; a staff role's overwrite removed entirely | structure |
| A role's position changes | structure, so the warning about managed roles above lobot shows or clears quickly |
| Bot removed; server renamed | sets `bot_removed_at`; updates `guild_name` |
| A message lobot didn't send in `#help`'s guide post | Deleted, staff messages included; nothing written |
| The guide post's first message, or the whole post, deleted | structure, so the post is replaced within seconds |

The guide post's listener (`on_message`) reads only discord.py's thread cache: a thread lobot owns, named the guide's title, with a message from anyone else. The title is reserved (`read_form` refuses it as a request title), so no database query is needed. `services/` can't import `core/discord/help.py`, which uses the models, so `leader.py` passes the title in (`help_guide_title`). A deleted message whose id is its channel's id is a post's first message, and the deletion handlers (`on_raw_message_delete`, `on_raw_bulk_message_delete`, `on_raw_thread_delete`) mark only when it's the saved `help_post_id`.

lobot sees its own changes too; repeated marks merge. The gateway is a convenience: the sweep and the Verify button cover anything missed during a deploy.

## Interactions

- Replies are ephemeral and work only in servers. Anything slower than Discord's 3 seconds is deferred and finished by editing the reply through the interaction token, which lasts 15 minutes and is never logged.
- **Commands** are registered by the leader at startup with a bulk overwrite, only when the definitions changed (Discord allows 200 creates per server per day). `/sync`, `/setup`, `/reset`, and `/delete-archived` set `default_member_permissions` to Manage Channels to hide them from ordinary members; the NEXUS `manage_discord` check is the real gate.
- **`/whoami`** counts only what eligibility counts, so an inactive account shows none, and a pending member is told to accept their invitation instead. **`/sync`** writes a full mark and replies with the last failure or warning.
- **The Verify button** (`custom_id` `nexus:verify:<Verified role id>`): already holding Verified, per the click payload, is answered without a database query; then a 10-second per-worker cooldown; then unlinked (instructions and the link button), inactive account, ineligible (no kick), or eligible (a member mark).
- `/link` and `/whoami` work for unverified members in `#verify` because slash commands need Use Application Commands, which `@everyone` keeps and which is separate from Send Messages.
- **Commands named in lobot's messages are clickable** (`</name:id>`, `mention()` in `services/discord/commands.py`). Ids differ per application and, in dev, per server, so each process looks them up in the background after its first interaction (`_load_command_ids`), never inside Discord's 3 seconds; until then, and for 5 minutes after a failed lookup, they're plain `/name`. Only Discord renders these, so text NEXUS's own pages show (build errors, sync warnings) keeps plain command names.
- **The #help buttons and forms** are in "Help forum".

## Help forum

- **The channel:** `#help` is a forum (type 15) in Volunteers. `@everyone` is denied Send Messages, which in a forum is what creating a post needs, and allowed Send Messages in Threads, so only lobot (Administrator) starts posts and every verified member can reply (`_fixed_overwrites` in `build.py`).
- **Tags:** Non-urgent, Semi-urgent, Urgent, and Resolved, all `moderated`, so only lobot and staff (Manage Threads) can change a post's tags. The build adds missing ones by name and leaves any others alone. A forum holds 20 tags, so when admins' own tags leave no room, lobot adds what fits and the sync warns about the rest.
- **Guidelines** (the forum's `topic`) point volunteers to the pinned post, since their New Post button is grayed out. lobot sets them only while they're empty, so an admin's own wording stays.
- **Pinned post:** "📝 Click here to create a request." (`GUIDE_TITLE`), a blurple box with the **Create Request** button and a line asking people not to send messages in it, pinned with the thread's `PINNED` flag, its message pinned inside it like a request's, and saved as `help_post_id` on the link. The id is saved before the pin, so a failed pin can't leave a post the next sync won't find; a sync re-pins an unpinned post, unarchiving it in the same edit since an unpinned post auto-archives, and when Discord refuses, the sync warns, saying to unpin the other when the forum is at its limit of pinned posts (error 30047). If it's gone, the next build or sync makes a new one; with no saved id, it first takes back lobot's own post with the guide's title among the server's active threads (lobot owns request posts too, so the title tells them apart), pinned or not, as after unlinking and adding lobot back.
- **Keeping the pinned post clean:** Discord has no per-thread permissions, and `@everyone`'s Send Messages in Threads lets anyone type in it; locking it would disable its button. So it's created with slowmode at Discord's maximum, 21600 seconds (`GUIDE_SLOWMODE_SECONDS`; lobot isn't held by it), the gateway deletes anything anyone else sends in it, and every build and sync checks it. `guide_intact` reads the post and its newest 3 messages: it must be in the forum, named `GUIDE_TITLE`, with its first message present and showing `guide_post()` (`_shows`), and every message lobot's. A clean post holds at most 2 (the first message and Discord's "pinned a message" notice, sent as lobot), so a stray message either shows or pushes the first one out of the 3. When it isn't intact, `SetUpHelp` deletes the post, then creates a new one; deleting first, because a forum pins one post and the new one's pin would be refused while the old one is pinned. An unpinned post or a changed slowmode is fixed by an edit instead (`guide_settled`), the slowmode in its own call so a refused pin can't stop it. Being intact doesn't depend on being pinned, so a forum where staff pinned another post gets one new guide post and then only the warning. The text has no `mention()`: command ids resolve per process, so the text would flip between `/name` and `</name:id>` and sync would replace the post each time. Every field lobot sends must come back from Discord unchanged, or sync would replace the post (or edit `#verify`) every time.
- **If Discord refuses the forum** (a 4xx on create), lobot stops managing any old forum id, so `/reopen` names plain #help instead of linking a deleted channel; the rest of the plan still runs, `execute` returns the reason in its `Outcome`, the sync warning says help requests are off, and a structure mark is due within the hour to try again.
- **Requesting help:** Create Request, or `/request` run anywhere in the server, opens a form (a modal with Labels): Urgency, Event (the requester's event assignments on the track, at most 24, plus Other), Title, and Details. Only linked, active, eligible members get it, and only once `#help` exists. The guide post's title is refused as a request title. Submitting answers with a deferred reply; a background task creates the post (`[Event] Title`, or just the title for Other, and the urgency tag), pins its first message, saves a `discord_help_requests` row, and edits the reply with a link. If the row can't be saved, lobot deletes the post, since its buttons would find no record, and says to try again. One request per person per 30 seconds, per worker; a post that fails doesn't count.
- **Who's pinged:** the runners of the event's zone (`resolve_track_zones`), meaning active members with an assignment on that zone on the track, pinged by their linked Discord account. When the request is Other, the event has no zone, or none of its zone's runners has linked Discord, every runner on the track is pinged instead. Runners without a linked account are listed by name. With no runners at all, nobody is pinged. Pings use `allowed_mentions.users`, so nothing else in the text can ping; that list only narrows the mentions in the text, so a runner must be mentioned to be pinged. The requester is pinged too. When the runners don't fit in the post's 4000 characters, the post counts them and a plain-text message right after it mentions as many of the linked ones as fit in 2000 characters (`runner_pings`), so the details are never cut. If that message fails, the requester's reply says the runners weren't pinged.
- **The post's first message** is a Components V2 box (`post_message`) with its edge colored by urgency: a `### [Urgent] Circuit Lab C` heading; **Where** (where the event is on the track, as event locations show it, like `RH 101, 102`), **Requested by**, and **Zone runners** lines; a separator; the details; and **Mark Resolved** and **Edit Request**. Resolve swaps its urgency tag for Resolved, so filtering by urgency finds only open requests, turns the box gray with a `[Resolved]` heading, swaps the buttons for **Reopen**, and posts who resolved it and that `/reopen` reopens it; Reopen, or `/reopen` run in the post, undoes that and posts who reopened it. `/resolve` and `/edit` run in the post do what Mark Resolved and Edit Request do, through the same checks (`_set_request_resolved`, `_edit_form`); outside a request's post, all three say where to run them. A V2 message's buttons are part of its layout, so every change redraws the whole message from the row (`_post_view`, `_show_post`): the click commits the new state and a background task shows whatever state the row holds when it runs, and a post's redraws take turns (`_redraw_locks`), so two quick clicks can't leave the post out of order, and a click that changes nothing still repairs a post that missed an update. An edit's task reads the row the same way, so it can't undo a resolve that landed after the edit was saved. Resolving doesn't archive the post: the client disables buttons in an archived post for anyone without Manage Threads, so the requester couldn't reopen it. For the same reason posts are created with the longest auto-archive time, a week. A redraw replaces only lobot's tag, so tags staff add to a post stay (up to Discord's 5 a post). Both unarchive a post Discord archived for inactivity before editing it. The requester, staff (Administrator or Manage Threads in the click's `member.permissions`), and the runners the request pings can resolve and reopen. Only the requester and staff can edit, and not while resolved.
- **Editing** opens the form filled in with the current answers, then updates the message, tag, and title. The form's `custom_id` carries the request's `updated_at` (`edit_form_id`), since the client restores an unsubmitted form's answers by `custom_id` and would otherwise show answers from before someone else's edit; a form whose id no longer matches is refused, so a stale form can't undo a newer edit. The event list is the requester's, plus the request's current event, still within a select's 25 options. Editing a message's mentions doesn't notify anyone, so an edit that moves the request to another zone pings that zone's runners in a new message (`pinged_zone` compares the zones). A move within a zone pings no one, and neither does a move from a request that pinged every runner on the track, like Other. The pings go out even if the redraw fails, since a retry finds nothing moved. Every change of event posts "This request is now about …" in the post, with the pings only when the move pings. Edits that keep the event ping no one. An edit that would ping has the same 30-second per-person cooldown as a new request (`_help_moves`), and is refused during it, so switching the event back and forth can't keep pinging every runner. The title is saved right away. When Discord holds the rename (two per 10 minutes), the reply says when the new title will show, and the edit's background task waits out the hold (`_rename_later`), then renames the post to the title the row holds by then, taking turns with redraws (`_redraw_locks`), so the last edit's title wins. One wait per post (`_renames_pending`), so edits during it don't queue more. A resolve or reopen whose redraw Discord holds waits the same way. The wait lives in the process: a restart drops it, and the next edit, resolve, or reopen renames the post if its name differs.
- **The row is the record:** `discord_help_requests` keeps the requester's Discord id, event (null for Other), urgency, title, details, and when it was resolved, so buttons and edits never parse the message back.

## Discord behavior this relies on

Checked on 2026-10-16 against Discord's developer docs and the discord.py 2.7.1 source. ⚠️ marks what Discord doesn't document.

- **Overwrites:** `@everyone`'s applies first, then all of a member's role overwrites combined (deny, then allow, so allow beats deny across roles), then the member's own. Administrator and the server owner skip overwrites.
- **A bot can only allow or deny overwrite bits, and give role permissions, that it holds itself,** and can only assign, edit, or reorder roles below its own highest role, or rename members whose highest role is below it. Nobody can rename the server owner.
- **Pin Messages and Bypass Slowmode** were split out of Manage Messages in 2025, so the staff set lists both.
- **Forums** (checked 2026-12-03): creating a post needs only Send Messages in the forum; replying in any thread needs Send Messages in Threads. A forum holds up to 20 tags of up to 20 characters; a `moderated` tag needs Manage Threads to add or remove. A pinned post never auto-archives. Archived threads are immutable until unarchived, and a reply unarchives one. Creating a forum worked on a non-Community server, despite support threads saying otherwise.
- **Modals** (checked 2026-12-03): since August 2025, string selects and text inputs go inside Label components, at most 5 to a modal, labels up to 45 characters; a select holds up to 25 options. A modal can answer a command or button, never another modal. ⚠️ Whether thread renames share the two-per-10-minutes channel limit isn't documented; the edit path treats them as if they do.
- **Components V2** (checked 2026-12-03): a message with the `IS_COMPONENTS_V2` flag (1 << 15) is laid out in components (containers with an accent color, text displays, separators, action rows) and can't have `content` or embeds. Its text displays hold up to 4000 characters together, and mentions in them ping as `allowed_mentions` allows. An edit replaces the whole layout.
- **Forum post slowmode and messages** (checked 2026-12-07, live with the dev bot): `POST /channels/{forum}/threads` accepts `rate_limit_per_user`, and `PATCH /channels/{thread}` sets it. Bots aren't held by slowmode. A forum post's first message has the thread's id; pinning it inside the post adds a type 6 (`CHANNEL_PINNED_MESSAGE`) message authored by the bot, so a clean guide post lists `[pin notice, first message]`. Deleting the first message leaves the thread, and `GET /channels/{post}/messages/{post}` answers 404 code 10008. A Components V2 message comes back with an `id` on every component and `"spoiler": false` on the container, and the rest exactly as sent; a classic message's components come back with `id`s added. A post's name, emoji included, comes back as sent. Each thread has its own `rate_limit_per_user` (0 to 21600); a forum's default is only copied at creation.
- **Message events** (checked 2026-12-07, live with discord.py): with the `guilds` and `guild_messages` intents and `max_messages=None`, `on_message` fires for messages in a forum post the bot created, with `message.channel` a cached `discord.Thread` carrying `name`, `owner_id`, and `flags.pinned`, the bot's own messages included. Deleting a post's first message dispatches `on_raw_message_delete` with `message_id == channel_id`; deleting a post dispatches `on_raw_thread_delete`. `guild_messages` isn't privileged. A command can answer with a modal, as a button can.
- **Locked posts** (checked 2026-12-03, by hand): a locked post blocks messages from anyone without Manage Threads, but its buttons stop working for them too, so the guide post can't be locked.
- **2FA:** Kick, Ban, Administrator, Manage Channels, Manage Messages, Manage Roles, Manage Webhooks, and Manage Threads require the bot's owner to have 2FA in servers with server-wide 2FA.
- **Limits:** 50 channels per category, whoever made them (a create or move past that is a 400, code 50035); channel names 1 to 100 characters. ⚠️ 250 roles and 500 channels per server come from error codes 30005 and 30013 as listed by discord.js; roles from other integrations count toward the 250.
- **Bulk reorders:** at most one channel per call may change `parent_id`, so moves between categories are one call each.
- **Install:** the token response carries `guild` only in a full code grant with a scope beyond `bot` and `applications.commands`. ⚠️ The docs don't say whether the bot joins at Authorize or at the code exchange; leaving in the callback and the sweep's one-hour grace cover both.
- **Interactions:** with an endpoint URL set, they come only over HTTP, never the gateway. ⚠️ Link buttons in ephemeral replies aren't documented, but work.
- **Gateway:** 1,000 identifies per 24 hours. Closing with code 1000 or 1001 shows the bot offline at once; other disconnects leave it shown online until the session times out.
- **discord.py:** `Client.start()` installs no signal handlers or logging, so it runs as a task on uvicorn's loop. With `MemberCacheFlags.none()` and chunking off, `on_member_join` still fires. Its reconnect loop logs every dropped connection at ERROR with a traceback; `QuietReconnects` (`main.py`) turns that into a WARNING. With `max_ratelimit_timeout` set, `Ratelimit.acquire` raises `RateLimited` whenever the bucket's reset is further off than the timeout, without looking at `Remaining`.
- **Role creates:** ⚠️ `POST /guilds/{id}/roles` answers with `X-RateLimit-Limit: 250` and `X-RateLimit-Reset-After: 691.2` on every call, a fresh server included (checked 2026-10-22).
- **Channel edits:** `PATCH /channels/{id}` answers `X-RateLimit-Limit: 10` and `Reset-After: 10` (checked 2026-11-30), well under `RENAME_WAIT`. The two-renames-per-10-minutes limit doesn't show in those headers; it arrives only as a 429 whose `retry_after` runs to the end of the window.

## Tests

- `tests/discord_fake.py` is an in-memory Discord server with `DiscordRest`'s interface, installed by the autouse `mock_discord_rest`, which refuses a category's 51st channel as Discord does. `mock_discord_http` stubs Discord's OAuth endpoints, and `tests/conftest.py` makes the real REST client refuse every call, so no test can reach Discord.
- `discord_on` turns the feature on with dev-shaped settings; `DISCORD_TEST_KEY` signs interaction requests.
- `layout.py` has pure unit tests; the build and sync tests run against real NEXUS data and the fake server.

## Deferred

Zone roles and zone channels (categorizing by zone is supported), the `guilds.join` scope, and an email when someone is removed from a tournament.
