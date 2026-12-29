# Email outbox

Every email NEXUS sends is first a row in `email_outbox`, written in the same transaction as the change that caused it, and is sent later by the leader. No email is lost to a failed send or a restart, and SES pacing covers the whole account rather than each process. The code is `app/core/email_outbox.py`; bounces and complaints are in [email-bounces.md](email-bounces.md).

## Queuing

- Routes call `queue_email(db, to, email, ...)` with an `Email` from a builder in `email_service` (`sign_in_code_email(code)`, `invite_email(...)`, and so on), then commit. Nothing is sent if the transaction rolls back.
- The row stores the rendered subject, plain text, and HTML, so a deploy that changes a builder can't break rows already waiting. The text and HTML are cleared as soon as the row finishes, since they hold codes and links.
- The row's `kind` says which email it is (`EmailKind` in `email_service`). A new builder needs a new kind, and a label for it in the frontend's `lib/adminEmails.ts`.
- `queue_email` returns `False` when the address hard-bounced, or complained and the email isn't about the account's security. The row is then written as `skipped`, with no text, so admins can see it. The code routes answer `email_undeliverable: true` then.
- A code email passes `email_code=` and a link email passes `link_token=`. The row expires with its code or link, and is skipped once that's used, replaced by a newer one, or expired. A resent code marks the older queued email `skipped` at once. Other emails, and invitations even though they have a link, expire after 3 days (`LIFETIME`).
- Invites and announcements (`Email.unsolicited`) get priority 1 and everything else 0. The drain always takes the lowest priority first, so a code waits at most for the one send in flight, even behind a large import.
- Invites and import invitations carry an `OutboxAudit`. The drain writes its `invite_email_sent` or `member_invite_sent` entry once the email is sent or fails for good, so the audit log records outcomes. A suppressed address gets its `failed` entry when it's queued.
- An email to every active user passes `announcement=`, which sets the row's `announcement_id` and sender. The `Announcement` keeps the text after its outbox rows are purged. `POST /admin/announcements/` inserts it by the client's `send_key` first, so a repeated send queues nothing, and rolls everything back when there are more recipients than the account has emails left.
- `queue_email` sends `pg_notify('email_outbox')`, which reaches the drain when the transaction commits.

- `tournament_id` is the tournament a row is from or about. The two are told apart by `unsolicited`: invites and import invitations are the tournament's own (announcements are unsolicited too, but have no tournament), and anything else (`tournament_request`, `tournament_verified`, and so on) is NEXUS's email about it, passed as `queue_email(..., tournament_id=)`. Only the tournament's own count toward its quota and need it to be verified.

## Verification and the daily quota

Code: `core/tournament/email_quota.py` and `core/tournament/requests.py`.

- Only a tournament with `is_verified` can send its own email, up to `daily_email_limit` (null for the default, 500) in any 24 hours.
- Usage is counted from the outbox, not stored: the tournament's own rows created in the last 24 hours, except `skipped` ones. A failed email counts, since SES may have been asked to send it. Finished rows are kept for 30 days, so the purge never affects the count.
- A route that sends calls `lock_email_quota` before it changes any membership, then queues, then calls `require_quota`, which rolls the whole request back when it's over. The lock on the tournament row (`FOR NO KEY UPDATE`) lasts until the commit, so two requests can't both take the last emails. Both refusals are a 403 whose text the UI shows as is.
- The drain checks `is_verified` again, so unverifying a tournament skips its invites still waiting.
- A `TournamentRequest` asks an admin for verification or a higher limit. Asking again adds a row, and a partial unique index allows one pending request of each kind per tournament. Sending never reads this table, only the two columns on the tournament.
- Admins can also set either column directly. Verifying approves a pending verification request, and setting a limit approves a pending limit request that asked for no more than that. Only a verified tournament can be given a limit, and unverifying one returns it to the default.
- Every change to either column calls `lock_email_settings` first, which locks the tournament row, and only then locks a request. Two admins deciding at once can't both act, or deadlock.
- Verifying emails everyone with `manage_tournament` (`users_with_permission`), whether or not anyone asked. A decline or a new limit emails only whoever asked.

## The drain

- `EmailDrain` runs in the leader (`app/core/discord/leader.py`), whether or not Discord is on. It wakes on `LISTEN email_outbox`, or every 5 seconds, so a lost notification only delays an email.
- `claim_next` takes the next due row with `FOR UPDATE SKIP LOCKED` and leases it for 2 minutes (`LEASE`, longer than botocore's 4 attempts with their timeouts). Every time is database time (`clock_timestamp()`), never a replica's clock.
- Before sending, it re-checks the row: expired, the address bounced or complained since it was queued, the code or link is dead, the invite was turned off, the tournament that sent it stopped being verified, or the member an invitation is for is gone, no longer pending, or has a different email. Such a row finishes as `failed` (expired) or `skipped` without being sent.
- Sends are paced `1 / SES_MAX_SEND_RATE` seconds apart. Set the rate to the account's quota; it isn't divided by replicas.
- On success the row becomes `sent` with SES's message id. `mark_sent` and the other finishers act only on a row still `queued`, so a row another leader finished writes nothing twice.
- A leader stopped mid-send (a deploy) makes the row due again at once. A leader that dies leaves the row to its lease.

## Errors

`classify()` sorts what `_send` raises after botocore's retries, by the error codes in SES's [SendEmail reference](https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html) and [common errors](https://docs.aws.amazon.com/ses/latest/APIReference-V2/CommonErrors.html). SES documents two cases only by their message ([quota errors](https://docs.aws.amazon.com/ses/latest/dg/manage-sending-quotas-errors.html), [unverified addresses](https://docs.aws.amazon.com/ses/latest/dg/troubleshoot-error-messages.html)), and boto3 warns that messages can change; if one does, that error falls back to a retry.

| Kind | Errors | What happens |
|---|---|---|
| Account | An exhausted daily quota (a throttling error whose message is `Daily message quota exceeded`), `AccountSuspendedException`, `SendingPausedException`, `MailFromDomainNotVerifiedException`, `NotFoundException` (taken to mean a missing configuration set; SES doesn't document which error that gives), any 401 or 403 (credentials and permissions), and an `Email address is not verified` error that names the sender address | The row is released untouched and the drain stops sending for 15 minutes, logging an error. Rows keep their own expiry meanwhile. |
| Rejected | `MessageRejected` (such as an unverified recipient in the sandbox), `BadRequestException` | The row fails at once. |
| Transient | Throttling that outlasted botocore's retries (`Maximum sending rate exceeded`), `LimitExceededException` (a resource-count limit, not a sending quota), timeouts, connection errors, 5xx, anything else | The row backs off exponentially from 10 seconds up to an hour, and fails once its next try would come after it expires. |

Every final failure logs a warning with the address, subject, and error, which stays in `last_error`.

## Guarantees and limits

- **At least once.** SES v2 `SendEmail` has no idempotency token, so an email whose acceptance wasn't recorded (a crash or read timeout after SES took it, or a stopped leader) is sent again. A duplicate code or invite is harmless; a lost one isn't.
- **Leader handover.** During a deploy the new process takes the leader lock within about 30 seconds, and after a crash within about 2 minutes, so an email can wait that long. Two leaders overlapping during a handover never send the same row (the lease), but can briefly send at twice the rate; SES throttles and botocore retries.
- **Order.** Emails of one priority go out in the order they became due, not strictly queued order, since a retried email keeps its place by its next attempt.
- A user deleted while a code or link email waits takes the email with them (cascade). One already sent stays, and still counts toward its tournament's quota. A notice already describes something that happened, so it still goes to the address it was queued for, even if the account's email changes.

## Monitoring and retention

- The drain logs an error at most every 5 minutes while any queued row has been due for over 10 minutes, which means it's paused or stuck.
- Admins see every row at `GET /admin/emails/`, without its text. A bounce or complaint SES reports later is noted as the row's `report`, found by its `ses_message_id`.
- `GET /admin/emails/usage/` shows admins how much of the SES account's 50,000 a day is taken (`account_usage`): every row sent in the last 24 hours or still queued, by `finished_at` rather than the `created_at` a tournament's quota uses. SES's quota is a rolling 24 hours too. Email sent from the same AWS account outside NEXUS isn't counted.
- The leader's scheduler deletes sent, skipped, and failed rows 30 days after they finish (`purge_finished`, hourly at :35). Expired codes, password reset links, and undo links are deleted in the same job (`purge_expired`), unless their email is still queued. A row drops its link to its code or link when it finishes, so it stays after they're deleted. Invitation links are kept.
- Deleting an under-13 account deletes every row to its addresses at once (`erase_emails_to`). Any other deleted account's rows stay until the purge.

## In tests

The `client` fixture runs the drain over the test session after every request, so a route's emails have reached the `mock_send_email` stub by the time the response returns. Call `hold_emails()` after signing in to keep later emails queued, and `deliver_emails(db)` to send them.
