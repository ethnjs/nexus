"""
Idempotent seed for the University lookup table.

Safe to run in ANY environment (dev or prod) — uses ON CONFLICT DO NOTHING
keyed on the unique `name` column, so it never duplicates or overwrites
existing rows. Intended to be called every startup from the lifespan,
same as seed_canon_events.

Run directly:
    python -m app.db.seed_universities
"""

import logging

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# name -> (abbreviation, location, email domain)
UNIVERSITIES = {
    "University of California, Irvine": ("UCI", "Irvine, CA", "uci.edu"),
    "University of California, Los Angeles": ("UCLA", "Los Angeles, CA", "ucla.edu"),
    "University of Southern California": ("USC", "Los Angeles, CA", "usc.edu"),
    "University of California, San Diego": ("UCSD", "La Jolla, CA", "ucsd.edu"),
    "University of California, Santa Barbara": ("UCSB", "Santa Barbara, CA", "ucsb.edu"),
    "Stanford University": ("Stanford", "Stanford, CA", "stanford.edu"),
    "University of California, Berkeley": ("UC Berkeley", "Berkeley, CA", "berkeley.edu"),
    "University of California, Davis": ("UC Davis", "Davis, CA", "ucdavis.edu"),
    "California Institute of Technology": ("Caltech", "Pasadena, CA", "caltech.edu"),
    "University of California, Riverside": ("UCR", "Riverside, CA", "ucr.edu"),
    "University of California, Santa Cruz": ("UCSC", "Santa Cruz, CA", "ucsc.edu"),
    "University of California, Merced": ("UCM", "Merced, CA", "ucmerced.edu"),
    "Harvey Mudd College": ("Harvey Mudd", "Claremont, CA", "hmc.edu"),
}


def seed_universities(db: Session) -> None:
    """
    Upsert universities by unique `name`. Safe to call on every startup in
    every environment — existing rows are left untouched.
    """
    from app.models.models import University

    values = [
        {
            "name": name,
            "abbreviation": abbreviation,
            "location": location,
            "email_domains": [email_domain],
        }
        for name, (abbreviation, location, email_domain) in UNIVERSITIES.items()
    ]
    stmt = insert(University).values(values)
    stmt = stmt.on_conflict_do_nothing(index_elements=["name"])
    db.execute(stmt)
    db.commit()

    logger.info("Seeded/verified %d universities.", len(UNIVERSITIES))


if __name__ == "__main__":
    from app.db.session import SessionLocal

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with SessionLocal() as db:
        seed_universities(db)
