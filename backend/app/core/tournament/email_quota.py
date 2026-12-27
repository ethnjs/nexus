from app.models.models import Tournament

DEFAULT_DAILY_EMAIL_LIMIT = 500
# The SES account's own daily quota, which every tournament shares.
MAX_DAILY_EMAIL_LIMIT = 50_000


def daily_email_limit(tournament: Tournament) -> int:
    if tournament.daily_email_limit is not None:
        return tournament.daily_email_limit
    return DEFAULT_DAILY_EMAIL_LIMIT
