# Guests and pending members

A tournament membership is one of three things. Code: `app/core/tournament/guests.py` and the membership routes.

| | `user_id` | `accepted_at` | `is_guest` | `person` |
|---|---|---|---|---|
| Member | set | set | false | none |
| Pending (invited) | set | null | false | set |
| Guest | null | null | true | set |

Two CHECK constraints on `tournament_memberships` hold the shape: a guest has no account and is never accepted, and anyone else has one. Whether a `MembershipPerson` exists is left to the code.

## Who they are

- A member is their account. A guest or pending member is their `MembershipPerson`: what staff or an import entered (name, email, phone, pronouns, school or employer, year, major, graduation year, shirt, dietary, and free-text experience). Staff reads go through `TournamentMembership.member_user`, which returns that record in `User`'s shape (`PersonAsUser`: no account id, maybe no email) or else the account. `MembershipFullResponse.user` is `MemberUserRead` for that reason.
- Profile filters (affiliation, year level) match an accepted member's account or a guest's or pending member's entered details (`_on_profile` in `member_filters.py`). Experience filters match only accounts, since entered experience is free text.
- A guest whose entered email is on the account of a member here (their primary, or any verified one) is flagged `also_member`: likely one person twice, after a guest joined on their own.

## Pending

- Imports make every new membership pending, and so does switching a guest to pending. Either links the account with the entered email, or, with none, an invited `User` made from the entered details, so it shows in the admin users table. An account that already existed is never changed.
- Linked is not accepted: until `accepted_at` is set, staff see only the `MembershipPerson`. Anything staff read through the account checks `accepted_at`: the roster's name search and profile filters, a user's list of tournaments on their profile, and `resolve_person_refs`, which names a pending member as entered. The member sees the tournament, `/members/me/`, their imported response, and the accept modal. They can't submit or edit a form response until they accept, so declining leaves nothing of theirs in availability, lunch, event preferences, or track statuses.
- A pending member's roles grant nothing until they accept: `get_user_permissions` and `get_highest_rank` count only an accepted membership, so staff can assign roles ahead of time without handing over permissions, and lobot's eligibility, `/whoami` and Verify treat them the same way (see `discord.md`).
- Accepting (`POST /members/me/accept/`) sets `accepted_at` (and `age_consented_at` when the tournament collects age), and deletes the `MembershipPerson`, so staff see the member's own profile from then on. Joining by code while a pending membership waits for you accepts that one instead of making a second. Claiming an invited account by signing up accepts nothing.
- Declining is `DELETE /members/me/` while pending. It turns the membership into a guest with `declined_at` set (`make_declined`): the account is unlinked, and what staff entered, imported and assigned stays, but any response the person submitted themselves (possible before submitting required accepting) is deleted. Its `membership_declined` audit entry names the person as entered, never the account. Making them pending again clears `declined_at`, and only staff removing them deletes the row.
- `queue_invitation` (`core/tournament/invitations.py`) sends every invitation. Adding someone by import and making a guest pending always email them, so both need a verified tournament with emails left (see [email-outbox.md](email-outbox.md)). An invitation still queued when they stop being pending, are removed, or have a different email isn't sent (`_dead` in `core/email_outbox.py`).
- `POST /members/invites/` invites pending members again, with Remove's rank check, and returns each one's result: `queued`, or why nothing was sent (`cannot_invite` for a deactivated or locked account, whose owner couldn't sign in to accept). Only this route has a wait: an address already invited to the tournament in the last 24 hours, by any means, isn't emailed again. That counts `member_invite_sent` entries with status `sent` and invitations still queued in the outbox, but not failed ones. `include` (`guest`, `declined`) also invites those among them, making them pending as the switch does: no wait, but someone whose address is suppressed keeps their status, so staff can still correct the address.

### The invitation link

The email links to `/invitation`, with a token (`verification_tokens`, purpose `invitation`) and the invited address in the fragment, which never reaches a server log. `POST /invitations/lookup/` says who it's for, and looking it up never uses it, so email scanners can't. The page then sends the visitor to sign up, to sign in, or on to the tournament, or asks whether to add the address to the account they're signed in to. Sign-up and sign-in lock the email field to the invited address, except when someone chooses to sign in to an account under another email.

- For one purpose the token stands in for a code to the invited address: putting it on another account (`POST /invitations/add/`, `adds_address`). It does that for 7 days, only until a newer invitation to the same tournament replaces it, and never once the address is on an account someone uses. Signing up needs no token, only a code sent to the invited address, so an expired link still works for that.
- Nothing marks the token used. Signing up claims the account, and adding the address deletes the invited account and every link sent to it. A link that's gone sends the visitor to its tournament.
- Adding also needs a code sent to the primary. Someone already signed in enters one for this alone (purpose `invitation`), however recently they stepped up, since the browser may be someone else's. Someone who signed in from the link with a code sent to their primary needs no second one for 10 minutes (`sessions.invitation_id`, `approved_by_sign_in`). That's the only sensitive action a sign-in code allows.
- The page names the address and says that whoever reads it will be able to sign in, and always waits for a click. Without that, anyone could invite their own address, send the link to someone else, and end up with a way into that person's account.
- From the link, Google is held to one account (see `oauth-identities.md`).

### An invited address added to another account

Someone invited under one address may already use NEXUS under another. They can add an address that only an unclaimed `invited` account has, once they enter the code sent to it, from the invitation's link, or by connecting a Google account that proves it (see `oauth-identities.md`). An address on any other account is refused.

- `absorb_invited_account` moves the invited account's pending memberships, with their answers, to the person's account, still pending, and deletes the invited account.
- Where the person is already in that tournament, the invited membership becomes a guest instead, flagged `also_member`. The `member_switched` entry has no actor and names the person as entered, as declining does, since staff may not know whose address it is.
- Removing the address later, or undoing its addition, takes only the address. The invitations stay with the account.

## Guests

- A guest never has an account and is never looked up by email, so their email is only contact info: it can't link them, invite them, or show them the tournament. Staff add guests with `POST /members/`, or an import adds them when `ImportSource.as_guests` is on.
- Only a guest's details can be edited (`PATCH /members/{id}/` with `person`). A pending member's come from their invitation; a member edits their own profile.
- `PATCH /members/{id}/` with `is_guest` switches between guest and pending. Becoming pending needs an email (`make_pending`), one that isn't unverified on someone's account, and always sends the invitation (`queue_invitation`), and the response's `invite_result` says whether it was queued. Becoming a guest unlinks the account (`make_guest`); an invited one stays in the admin users table.
