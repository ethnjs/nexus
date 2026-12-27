from datetime import datetime

from pydantic import BaseModel


class EmailUsageRead(BaseModel):
    limit: int
    # Queued or sent in the last 24 hours.
    used: int
    # 0 while the tournament is unverified, whatever its limit.
    left: int
    # When the oldest of those stop counting, and how many do. Null when none were sent.
    next_freed_at: datetime | None
    next_freed_count: int
