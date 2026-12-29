from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, joinedload

from app.core.auth import require_admin
from app.core.email_codes import require_recent_code
from app.core.email_outbox import queue_email
from app.core.email_suppression import suppressed_emails
from app.core.security_log import full_name
from app.core.tournament.email_quota import MAX_DAILY_EMAIL_LIMIT, account_usage
from app.db.session import get_db
from app.models.models import Announcement, User, UserEmail, UserSession
from app.schemas.announcement import (
    AnnouncementAudience,
    AnnouncementContent,
    AnnouncementCreate,
    AnnouncementPage,
    AnnouncementPreview,
    AnnouncementRead,
)
from app.services import email_service
from app.services.email_service import Email, announcement_email

router = APIRouter(prefix="/admin/announcements", tags=["admin"])


def _email(content: AnnouncementContent) -> Email:
    return announcement_email(
        content.subject,
        content.heading,
        content.body,
        content.button_label,
        content.button_url,
    )


def _audience(db: Session) -> list[str]:
    """Every active user's primary address, blocked ones included."""
    rows = (
        db.query(UserEmail.email)
        .join(User, UserEmail.user_id == User.id)
        .filter(User.status == "active", UserEmail.is_primary)
        .order_by(UserEmail.id)
    )
    return [email for (email,) in rows]


def _emails_left(db: Session) -> int:
    used, _ = account_usage(db)
    return max(0, MAX_DAILY_EMAIL_LIMIT - used)


def _serialize(row: Announcement) -> AnnouncementRead:
    sender = row.sent_by
    return AnnouncementRead(
        id=row.id,
        subject=row.subject,
        heading=row.heading,
        body=row.body,
        button_label=row.button_label,
        button_url=row.button_url,
        recipient_count=row.recipient_count,
        sender_id=row.sent_by_id,
        sender_name=(full_name(sender) or sender.email) if sender is not None else None,
        created_at=row.created_at,
    )


@router.get("/", response_model=AnnouncementPage)
def list_announcements(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Every announcement emailed to all active users, newest first. Admin only."""
    query = db.query(Announcement).options(joinedload(Announcement.sent_by))
    if before_id is not None:
        query = query.filter(Announcement.id < before_id)
    rows = query.order_by(Announcement.id.desc()).limit(limit + 1).all()
    items = [_serialize(row) for row in rows[:limit]]
    return AnnouncementPage(items=items, next_before_id=items[-1].id if len(rows) > limit else None)


@router.get("/audience/", response_model=AnnouncementAudience)
def get_announcement_audience(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """How many people an announcement sent now would reach, and how many more emails NEXUS can
    send today. Admin only."""
    emails = _audience(db)
    return AnnouncementAudience(
        recipient_count=len(emails) - len(suppressed_emails(db, emails)),
        emails_left=_emails_left(db),
    )


@router.post("/preview/", response_model=AnnouncementPreview)
def preview_announcement(
    payload: AnnouncementContent,
    _: User = Depends(require_admin),
):
    """The announcement's HTML, as it would be emailed. Sends and saves nothing. Admin only."""
    html = email_service.render(_email(payload))[2]
    return AnnouncementPreview(html=html)


@router.post("/test/", status_code=status.HTTP_204_NO_CONTENT)
def send_test_announcement(
    payload: AnnouncementContent,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Emails the announcement to only the signed-in admin's primary address, with "[Test]"
    before its subject. Admin only."""
    email = _email(payload)
    email.subject = f"[Test] {email.subject}"
    queued = queue_email(db, current_user.email, email)
    db.commit()
    if not queued:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Your email address is blocked because it bounced or reported NEXUS as spam. "
            "Allow it again to get a test.",
        )


@router.post(
    "/",
    response_model=AnnouncementRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {
            "description": "A fresh code is needed first (detail.code step_up_required), or there "
            "are more recipients than emails left today"
        }
    },
)
def send_announcement(
    payload: AnnouncementCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
    _: UserSession = Depends(require_recent_code),
):
    """Emails the announcement to every active user. Admin only. Sending the same `send_key`
    again returns the first announcement without emailing anyone."""
    # A second request with this key waits here until the first commits.
    announcement_id = db.execute(
        insert(Announcement)
        .values(**payload.model_dump(), recipient_count=0, sent_by_id=current_user.id)
        .on_conflict_do_nothing(index_elements=[Announcement.send_key])
        .returning(Announcement.id)
    ).scalar_one_or_none()
    if announcement_id is None:
        return _serialize(
            db.query(Announcement).filter(Announcement.send_key == payload.send_key).one()
        )

    announcement = db.get_one(Announcement, announcement_id)
    left = _emails_left(db)
    email = _email(payload)
    announcement.recipient_count = sum(
        queue_email(db, to, email, announcement=announcement) for to in _audience(db)
    )
    if announcement.recipient_count > left:
        needed = announcement.recipient_count
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"This would send {needed:,} {'email' if needed == 1 else 'emails'}, but NEXUS "
            f"has {left:,} left of its {MAX_DAILY_EMAIL_LIMIT:,} every 24 hours.",
        )
    db.commit()
    return _serialize(announcement)
