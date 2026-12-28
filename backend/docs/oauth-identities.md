# OAuth identities

Google sign-in is an OIDC Authorization Code flow with PKCE and a nonce. FastAPI (Authlib) is the client. The browser only ever holds the `access_token` login cookie and, for the few seconds of the redirect, the signed `oauth_state` cookie.

`request.session` is that handshake cookie. It is not a login session and cannot be revoked; rotating `OAUTH_STATE_SECRET` invalidates any in-flight attempt. Login stays on `UserSession` and can be revoked as before.

## Sign-in and sign-up are one route

The rule: creating, claiming, or linking an account takes inbox proof, an emailed code or link. Google's `email_verified` claim is never that proof, so the callback ignores it.

`GET /auth/oauth/google/callback/` resolves in this order (`_sign_in_with_google`):

1. An `oauth_identities` row for this Google `sub` signs in to that user, with a `sign_in` code sent to the Google address, as a password sign-in's goes to the address typed. It can differ from the account's primary. An account locked for an under-13 date of birth goes to `/account-unavailable?reason=locked`, as a correct password does; any other inactive account gets `google_account_inactive`.
2. Otherwise nothing is created or linked yet. An account on this email (any verified address, or the primary) that can't sign in redirects with `google_account_inactive`, and one already linked to a different Google account with `google_link_exists`, both before any code is sent. Any other case starts a `sign_up` challenge that carries the Google `sub` and name (`email_codes.google_sub`, `first_name`, `last_name`) and emails the "Continue with Google" code.

`POST /auth/code/verify/` then looks at the account again, so a change since the callback counts (`finish_google_sign_up`):

- The Google account was linked to this email's account since the callback, say from Settings in another tab: sign in.
- No account: create it with the Google name, and link the identity.
- An account with no password, such as an invited placeholder: link the identity and activate it, filling in a missing name.
- An account with a password: link the identity, as Forgot password would let the same inbox take it over anyway.

Taking over an account that was already active, with or without a password, is treated like Forgot password: verify emails the "Google connected" notice and signs out the account's sessions. An invite has never been used, so it gets neither.

Each case looks at the account as it is at verify, so one created since the callback is linked like any existing one. Each marks the email verified. If the Google account was linked to another account in the meantime, or two inserts race, verify answers 409; starting with Google again works. A deactivated or locked account answers 400. Without a linked Google account nothing proves who's asking, so an age lock gets the same generic error as any inactive account.

Identities are keyed on `sub`, not email. Google emails can change.

## The emailed code

The callback creates no session. It redirects to `/sign-in` with the challenge in the URL fragment: `email`, `challenge_token`, `expires_in`, `resend_in`, `email_undeliverable=1` when the address bounced ([email-bounces.md](email-bounces.md)), and for a sign-up `google=link` or `google=sign_up`, which the code step uses to say whether Google will be connected to an existing account. The fragment never reaches a server, and the sign-in page saves the challenge, clears the fragment, and shows the code step. `POST /auth/code/verify/` then creates the session.

A second attempt within a minute gets 429 from `start_challenge`, so the callback sends only `email` (and `google`), and the page reopens the challenge this tab saved, or says to wait a minute.

While `LOGIN_CODES_REQUIRED` is false, a linked Google account signs in directly, as password sign-in does. A sign-up still needs the code. An admin-issued code works for a linked Google account's sign-in, but not for a sign-up.

## From an invitation

`POST /auth/oauth/google/invitation/` starts Google from an invitation's link (see `guests-and-pending-members.md`) and returns the URL as JSON, which keeps the token out of the query string. The callback checks which Google account came back, since `login_hint` only preselects one:

- The invited address has an account: only a Google account that signs in to it, or `google_invited_account`.
- Signing up (`new_account`): only a Google account with the invited address, or `google_invited_email`, on `/sign-up`.
- Signing in to add the address to another account: any Google account.

## Link and unlink

Linking starts at `POST /auth/oauth/google/start/`, which returns the Google URL as JSON instead of redirecting, so the frontend can run it through `useStepUp` first. `GET` on the same path is signed-out sign-in only. The POST clears the handshake cookie, records the signed-in user, and the callback checks the session is still that user. The Google email does not have to match the account's own. With Google unconfigured, the POST answers 503 with a message the Connect button shows.

Linking and unlinking need a step-up code (`require_recent_code`), as Discord's do: a stolen session could otherwise attach an attacker's Google account and keep signing in after the victim signs out everywhere. Linking and unlinking each email the owner a 7-day undo link (`undo_email_change`): undoing a link disconnects Google and removes the address linking added, and undoing an unlink reconnects the same Google account, in place of any connected since. Like every undo link, each also restores the account's emails (see [user-emails.md](user-emails.md)). Relinking the Google account that's already linked succeeds quietly and only refreshes its address.

Unlinking is also refused when the account has no password, since it would lock the account out. Google-only accounts set a password at `POST /auth/password/set/`, which requires a step-up code too, because there's no current password to confirm. Forgot password also works for them, as it does for any account with no password, so they aren't locked out while Google sign-in is down.

## Google's address

Google's address is one of the account's `user_emails`. It's the row that matches the identity's `email_at_provider`, so nothing else stores which one it is, and there may be none.

- **Trust.** Google's claim is enough to call an address verified only when Google runs its mail: Gmail, or Workspace (the `hd` claim), with `email_verified` (`google_proves_inbox`). A bounced address isn't verified this way. This never decides who may sign in, only the address's state on an account its owner has already signed in to.
- **Linking** adds the address, unverified if it isn't trusted (`connect_google`). An unclaimed invited account that has a trusted address is absorbed (`absorb_invited_account`); an untrusted one gets `google_email_invited`, which says to add the address by code first. It's refused when any other account has the address, even unverified, or when the account is full (`MAX_EMAILS`).
- **Unlinking** leaves the address alone. Removing the address does disconnect Google, or an address its owner thinks is gone could still sign in. That's refused when the account has no password.
- **A changed address** is picked up at the next Google sign-in, before its code is entered (`refresh_google_email`). A trusted one replaces the old row, even the primary, and the old address gets a notice with no undo link. An untrusted one never replaces the primary: it's added unverified. If another account has the new address, the rows don't change and sign-in still works.

A sign-up is refused with `google_email_taken` when the address is another account's unverified extra.

## Redirect URI

The redirect URI is `FRONTEND_URL` plus `/api/proxy/auth/oauth/google/callback` (`google_redirect_uri()` in `core/oauth.py`), and Google's console must list it exactly. It goes through the Next.js proxy so `oauth_state` and the session cookie stay first-party, and so the callback carries the API key `RequestGate` requires; it isn't a public path. It has no trailing slash, because Next.js strips one before the route handler runs and the proxy adds it back toward the backend.

`oauth_state` is `SameSite=Lax`. `Strict` would drop the cookie on the cross-site return from Google.

## Adding a provider

`oauth_provider` is a native Postgres enum. A new value is a hand-written migration (`ALTER TYPE oauth_provider ADD VALUE 'discord'`), not autogenerate. `email_at_provider` is nullable for providers with no email, such as Discord. Authlib's HTTP client is `httpx2`, a direct dependency in `pyproject.toml` because Authlib does not declare it.
