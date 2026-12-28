# User emails

An account has up to five email addresses (`MAX_EMAILS`), one of them the primary. Code: `app/core/user_emails.py`, `app/api/routes/user_emails.py`, and the undo links in `app/core/auth.py`.

## Storage

- Each address is a `user_emails` row. An address belongs to one account, in any letter case: the column is unique and a check constraint keeps it lowercase.
- A partial unique index stops a second primary, but nothing in the database requires a first, so make every account with `new_user()`.
- `User.email` is the primary's address, read-only. Change it with `make_primary` (another of the account's rows) or `set_primary_email` (a new address in the same row).
- `verified_at` is set when a code or link sent to the address is used, or by a Google address Google can vouch for. A permanent bounce clears it ([email-bounces.md](email-bounces.md)).
- `label` is `school`, `work`, `personal`, or null. `clear_label` fills it only when the domain makes it obvious.
- Google's address is whichever row matches the Google connection's `email_at_provider`, so nothing stores which one it is ([oauth-identities.md](oauth-identities.md)).

## What each kind of address can do

| | Primary | Verified extra | Unverified extra |
|---|---|---|---|
| Sign in and reset the password | yes, even unverified | yes | no |
| Match an import, invitation, or guest | yes, even unverified | yes | no, and an import or invitation to it is refused |
| Get step-up codes, notices, and other NEXUS email | yes | no | no |
| Be seen by staff of the tournaments they've joined | yes | yes | no |

- Look accounts up by address with `users_by_email`, or filter with `USABLE_EMAIL`. A bare match on `UserEmail.email` would let an unverified extra, which may be someone else's address, stand in for its owner.
- Sign-in codes and password reset links go to the address typed. Invitations go to the address staff entered.
- Staff see a pending member or guest only as entered, so none of the account's addresses. Exports have the primary only.

## Changing addresses

- Adding, removing, and changing the primary each need a step-up code from the last 10 minutes (`require_recent_code`). Step-up codes go only to the primary, and a sign-in code doesn't count. Otherwise someone who got one address onto an account could sign in with it and take the primary. The one exception is adding an invited address from its link ([guests-and-pending-members.md](guests-and-pending-members.md)).
- Adding also needs a code sent to the new address. No row exists until it's entered.
- An address on another account is refused, unless nobody has signed up for that account (`is_unclaimed`). Then `absorb_invited_account` moves its invitations over.
- Only a verified address can become the primary, and the primary can't be removed. Someone who has lost their primary asks an admin.
- Removing an address, or replacing the primary, closes the codes and reset links already sent to it (`close_codes_and_links`).
- Call `lock_emails` before changing an account's addresses. It holds the account's row, so two requests can't both pass the checks.

## Undo links

Every change above, and connecting or disconnecting Google, emails the primary a link, good for 7 days, that restores the account to how it was before the change. A primary change emails the old primary.

- `create_undo_token` records the addresses and Google connection (`VerificationToken.undo`), so call it before making the change. Using the link puts those back and removes everything else, whatever was changed since. It also sets a new password and signs out every session.
- An address or Google account added, or an address verified, in the 7 days before the change isn't recorded, since an attacker may have added it first. The old primary always is, and so is whatever the change itself takes off.
- A link can only move the account back to an earlier state. It never opens a session or allows any other change, so a leaked one can't add an address.
- `POST /auth/email/revert/lookup/` says what a link would change (`plan_undo`), for the page to list first. It doesn't use the link up.
- The oldest link wins. Links don't replace each other, or an attacker could cancel the first by making another change, and using one closes every later one, which may have gone to an attacker's address.
- When another account now has an address or the Google account to put back, the rest is still restored, and the response's `restored` is false. If that was the old primary, another restored address that's verified takes its place.

## Admin changes

- Admins can change the primary (`PATCH /admin/users/{id}/`) or remove another address. An address already on the account is switched to. Any other replaces the primary and starts unverified.
- Nobody is emailed. Changing the primary closes every open link, undo links included, and removing an address closes the ones sent to it and every undo link, so an old link can't reverse the admin's change.
- Sessions stay signed in. To sign the user out too, lock or deactivate the account.
- Taking Google's address off disconnects Google even without a password, since Forgot password can set one.

## University suggestion

Onboarding preselects a university from the account's verified addresses (`suggest_university`), only while university and student status are both blank. `University.email_domains` match subdomains too, the longest winning, and a domain belongs to one university. The primary's match wins. Extras that point to different universities suggest nothing.
