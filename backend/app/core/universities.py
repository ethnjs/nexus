from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.models import University, User


def create_university_record(
    db: Session,
    name: str,
    abbreviation: str | None = None,
    location: str | None = None,
    email_domains: list[str] | None = None,
) -> University:

    university = University(
        name=name,
        abbreviation=abbreviation,
        location=location,
        email_domains=email_domains or [],
    )
    db.add(university)
    db.commit()
    db.refresh(university)
    return university


def check_if_university_exists(db: Session, name: str):
    existing = db.query(University).filter(University.name == name).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="University already exists"
        )


def check_domains_free(db: Session, domains: list[str], exclude_id: int | None = None) -> None:
    for university in db.query(University).order_by(University.name):
        taken = next((d for d in domains if d in university.email_domains), None)
        if taken is not None and university.id != exclude_id:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"{taken} already belongs to {university.name}."
            )


def university_for_email(universities: list[University], email: str) -> University | None:
    """The university whose domain `email` is under, the longest domain winning."""
    host = "." + email.lower().rpartition("@")[2]
    matches = [
        (len(domain), university)
        for university in universities
        for domain in university.email_domains
        if host.endswith(f".{domain}")
    ]
    return max(matches, key=lambda match: match[0])[1] if matches else None


def suggest_university(db: Session, user: User) -> University | None:
    """The university the user's verified emails point to, for someone who hasn't entered a
    university or student status. The primary's wins; extras that disagree suggest nothing."""
    if user.university_id is not None or user.student_status is not None:
        return None
    universities = db.query(University).all()
    found = {}
    for row in user.emails:
        match = university_for_email(universities, row.email) if row.verified else None
        if match is not None and row.is_primary:
            return match
        if match is not None:
            found[match.id] = match
    return next(iter(found.values())) if len(found) == 1 else None


def find_university(university_id: int, db: Session = Depends(get_db)) -> University:
    university = db.query(University).filter(University.id == university_id).first()
    if not university:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="University not found")
    return university
