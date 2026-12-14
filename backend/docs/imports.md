# Imports

An import brings a tournament's existing volunteer data (a Google Form's responses, or any CSV or XLSX) into NEXUS as responses to an **import form**. Code: `app/api/routes/form_imports.py`, `app/core/form/imports.py`, `import_sources.py`, `import_mapping.py`, `import_inference.py`, and `app/services/google_import.py`.

## Import forms

- An import form is a `Form` with `kind="import"`. Only imports fill it: it's never published, submitting or editing a response returns 409, and it can't join onboarding or have prerequisites (422).
- It has a `TournamentForm` row like any tournament form, so a member who was imported sees their response as completed and read-only. Everyone else gets a 404.
- Its questions can't be required or branch, since a row is stored whatever it leaves blank. A `track_status_*` question is the one place this lifts a rule: elsewhere it must be required.
- `Form.import_source` (`ImportSource`) says where rows come from (an upload's file type, or a Google Sheet's id and tab), and whether a Google Form supplied the questions.
- `FormField.import_mapping` (`ImportMapping`) says how a question reads the source, and with `lands_in`, where a column question's cells also land: Account email (matches or invites the row's person, and is required to run), Submitted time, or a profile column. Each destination is one question's, and the question keeps its answers too. Shapes are listed on the schema in `app/schemas/form_import.py`. A question with no mapping takes no data.
- Managers read and change these through `GET`/`PATCH /forms/{id}/import/` and `PUT /forms/{id}/fields/`. `GET /forms/{id}/` never includes them, so members don't see column headers or the spreadsheet id. A `PUT` without a question's mapping clears it, so saving an import form's questions also needs manage_members, like reading the mappings does.

## Sources

- Rows are never stored. Each dry run or import reads the source again: a Google Sheet is fetched, and an upload is sent again.
- Only the headers are kept, on `ImportSource.headers`, for the builder's column pickers. Every read of the source refreshes them, even a dry run or a run that fails, and picking a Google Sheet's tab reads that tab's.
- Uploads are multipart and capped at 4 MB, under Vercel's request limit, since they pass through the frontend's proxy. A source may have up to 5,000 rows and 200 columns.
- An `.xlsx` is also refused past 64 MB once unzipped (`MAX_UNZIPPED_BYTES`), checked from the zip's listed sizes before openpyxl opens it, since openpyxl reads a workbook's shared strings and styles into memory whole.
- A Google Sheet tab is streamed (`sheet_table`) and only up to the column limit. It's requested as compact JSON and refused past 48 MB of it (`MAX_SHEET_RESPONSE_BYTES`) or after about 60 seconds (checked between 64 KB chunks), with a 30-second timeout on each read. `table_from_grid` parses it with ijson a row at a time as it arrives, because parsed whole, a tab of blank or formatted cells takes up to 25 times its size in memory.
- Blank headers become "Column C" and repeated ones "Phone (2)", so every column has a unique name for mappings to use.
- Google access is one service account with read-only Sheets, Forms and Drive metadata scopes. A TD shares the sheet and form with its email as an editor (`GET /tournaments/{id}/imports/service-account/`). Credentials come from `GOOGLE_SERVICE_ACCOUNT_JSON`, or the file at `google_service_account_file` locally.
- Because every tournament reads through that one account, each Google read first checks the file's share list (`require_shared` in `form_imports.py`): the requesting user's NEXUS email must be on it by name. Domain, group and anyone-with-the-link shares don't count, and site admins skip the check. Google shows the share list only to an editor, which is why the account must be one; its scopes stay read-only.
- A Google Form is read by its edit link; the respondent link's id is one the API can't open. The API exposes neither which tab holds the responses nor a grid's "limit to one response per column", so the TD picks the tab and sets that in the builder.

## Inference

- Creating an import form proposes its questions (`infer_fields`). With a Google Form, the import form takes its title and description, its questions come first, in its order, with their types and full option lists. Then every column the form didn't cover is guessed from its values: `Title [Row]` groups become grids, cells joined with ", " become checkboxes, a few repeated values become a dropdown, and the rest become text.
- Person columns (email, name, phone, timestamp, and profile columns such as pronouns, affiliation, student status, year in school, university, employer, major, graduation year, shirt size and dietary restriction) are picked from the headers and become questions where their columns fall, landing in their destinations. `identity_of` in `imports.py` gathers them back into an `ImportIdentity` for a run.
- Questions taken from the Google Form (`ImportMapping.from_google_form`) keep its wording and options in the builder, because cells match option labels. Other questions stay editable. Display cleanup goes in each option's `value`.

## Running an import

`POST /forms/{id}/import/` does a dry run by default. A dry run does every write and rolls them back, so its report is exactly what the real run would do.

- The report lists everyone the import writes a response for (`people`). A dry run also returns `member_previews`: members-panel reads (`membership_detail`, as `GET /members/{id}/` builds them) taken before the rollback. Only a sample of 25 gets one, people with problems first, since a full read per person is too large for a 5,000-row source. `preview_row` asks for one row's instead, so the builder previews anyone else by running the dry run again. People, previews and the audit lookups are keyed by row number, since a guest row may have no email (`ImportPerson.email` is then null).

- A cell matches an option's label, ignoring case and spacing. Unmatched text becomes the Other answer when there is one. A cell that can't be read drops only that answer (a grid only that row) and is reported.
- A row with no usable email is skipped, unless the import adds guests (`ImportSource.as_guests`) and the row has a name. Among rows for the same person (the same email, or for a guest without one the same name), the newest timestamp wins, a missing one counting as oldest.
- A row matches someone already in the tournament by their account's email, then by the email entered for a guest or pending member, then, for a guest row without an email, by exact name among guests without one (two such guests with the name skip the row). A matched member stays what they were, and only their response and, if they haven't accepted, their entered details change.
- Anyone else becomes pending (`accepted_at` null), or a guest when the import adds guests. Pending: an email with no account gets an invited `User` with the row's name (a full name is split at the first space), phone and profile columns, and no password, An active or invited account that already existed is never changed. Either way the account is linked to the membership at once, and staff see only the entered details until its owner accepts (see guests-and-pending-members.md). A deactivated or locked account's row is skipped.
- An affiliation fills `university_id` when it names a listed university (by name or abbreviation) and the year-in-school column says the person is a student, or when there's no such column. Otherwise it's the `employer`. A student whose school isn't listed gets neither, and the report says so. See `_profile` in `import_mapping.py`.
- A sheet with separate columns uses the `university`, `employer` and `year_level` destinations instead, and a form can't pair them with `affiliation`. Each follows the row's status: a student gets the university and year, a non-student the employer, and the value that doesn't fit is left off without a problem. The year column takes "3", "3rd year", "Junior" or "Graduate" (`parse_year_level`), and says the status when no status column does.
- For every pending member and guest, the row's name, email, phone and profile columns replace what's entered for them (`MembershipPerson`, via `set_person` in `core/tournament/guests.py`), so their details follow each re-import until they accept. An accepted member's account is never touched.
- New memberships have `source="import"` and no roles. Track statuses come only from the answers, through the same write-through as a submission, over the questions the import read.
- Re-importing replaces the responses of the people in the source and keeps everyone else's. `submitted_at` and each answer's `answered_at` are the row's timestamp, or the import time when it has none.
- The real run logs `form_imported` with the ids it created, so an import can be undone later, and one `account_created` and `member_added` entry per person it creates an account for or adds (`member_added` says whether they're a guest). Each email is logged as `member_invite_sent` once it's sent or fails for good.
- With `send_emails`, each pending member the import adds gets an invitation that links to the tournament dashboard: an unclaimed (`invited`) account is asked to sign up with that address and accept, an active one to sign in and accept. Guests and people already in the tournament aren't emailed, so re-running an import doesn't email anyone twice. Signing up, or resetting the password, claims the invited account; see `find_claimable_user` in `app/core/users.py`.
- Imported answers show on members' records and exports like published forms' answers (`Form.answers_show_on_members`).
