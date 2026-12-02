# Guests and pending members

A tournament membership is one of three things. Code: `app/core/tournament/guests.py`, `get_own_membership` and `awaiting_memberships` in `app/core/tournament/memberships.py`, and the membership routes.

| | `user_id` | `accepted_at` | `is_guest` | `person` |
|---|---|---|---|---|
| Member | set | set | false | none |
| Pending (invited) | set or null | null | false | set |
| Guest | null | null | true | set |

Two CHECK constraints on `tournament_memberships` hold the shape: a guest has no account and is never accepted, and an accepted membership always has an account. Whether a `MembershipPerson` exists is left to the code.

## Who they are

- A member is their account. A guest or pending member is their `MembershipPerson`: what staff or an import entered (name, email, phone, pronouns, school or employer, year, major, graduation year, shirt, dietary, and free-text experience). Staff reads go through `TournamentMembership.member_user`, which returns that record in `User`'s shape (`PersonAsUser`: no account id, maybe no email) or else the account. `MembershipFullResponse.user` is `MemberUserRead` for that reason.
- Profile filters (affiliation, year level) match an accepted member's account or a guest's or pending member's entered details (`_on_profile` in `member_filters.py`). Experience filters match only accounts, since entered experience is free text.
- A guest whose entered email is the account email of a member here is flagged `also_member`: likely one person twice, after a guest joined on their own.

## Pending

- Imports make every new membership pending, and so does switching a guest to pending. An email with no account gets an invited `User`, linked at once, so it shows in the admin users table. An account that already existed is left unlinked: nothing about it touches the tournament until its owner accepts.
- `awaiting_memberships` finds the unlinked pending memberships whose entered email is a user's verified email. `get_own_membership` (the member-facing lookup) falls back to it, so that person can open the tournament, `/members/me/`, and their imported response, and gets the accept modal. Staff-only lookups use `get_membership_by_user`, which ignores it.
- Accepting (`POST /members/me/accept/`) links the account, sets `accepted_at` (and `age_consented_at` when the tournament collects age), and deletes the `MembershipPerson`, so staff see the member's own profile from then on. Joining by code while a pending membership waits for you accepts that one instead of making a second. Claiming an invited account by signing up accepts nothing.
- Declining is leaving (`DELETE /members/me/`), which deletes the membership and, through the cascade, its responses.

## Guests

- A guest never has an account and is never looked up by email, so their email is only contact info: it can't link them, invite them, or show them the tournament. Staff add guests with `POST /members/`, or an import adds them when `ImportSource.as_guests` is on.
- Only a guest's details can be edited (`PATCH /members/{id}/` with `person`). A pending member's come from their invitation; a member edits their own profile.
- `PATCH /members/{id}/` with `is_guest` switches between guest and pending. Becoming pending needs an email (`make_pending`) and can send the invitation (`send_email`). Becoming a guest unlinks any invited account an import linked (`make_guest`); that account stays in the admin users table, in no tournament.
