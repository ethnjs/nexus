from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

MappingShape = Literal["column", "grid", "ranked_rows", "ranked_cells"]

# Where a question's cells land besides its answers: the email that matches or invites someone,
# the response's submitted time, or a detail entered for a pending member or guest.
Destination = Literal[
    "email",
    "timestamp",
    "first_name",
    "last_name",
    "full_name",
    "phone",
    "pronouns",
    "affiliation",
    "university",
    "employer",
    "student_status",
    "year_level",
    "major",
    "graduation_year",
    "shirt_size",
    "dietary_restriction",
]


class ImportColumn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    header: str = Field(min_length=1)
    # The field's option (or grid row) this column fills; unset where the column is the
    # whole question, or a rank in order.
    option_id: str | None = None


class ImportMapping(BaseModel):
    """How one question on an import form reads the source. Stored on FormField.import_mapping.

    - column: one column, read by the question's own type.
    - grid: one column per grid row (option_id is the row); a cell names the picked column(s).
    - ranked_rows: one column per option; a cell names the option's rank from `rank_labels`.
    - ranked_cells: one column per rank, in rank order; a cell names the option at that rank.
    """

    model_config = ConfigDict(extra="forbid")
    shape: MappingShape
    columns: list[ImportColumn] = Field(min_length=1)
    # Cell text for rank 1, 2, 3...
    rank_labels: list[str] | None = None
    # A column mapping's raw cell text also lands here; each destination is one question's.
    lands_in: Destination | None = None
    # The question came from the Google Form, so its wording and options are the form's.
    from_google_form: bool | None = None

    @model_validator(mode="after")
    def _shape_fields(self) -> Self:
        per_option = self.shape in ("grid", "ranked_rows")
        if per_option and any(c.option_id is None for c in self.columns):
            raise ValueError(f"every column of a {self.shape} mapping names an option")
        if not per_option and any(c.option_id is not None for c in self.columns):
            raise ValueError(f"a {self.shape} mapping's columns name no option")
        if self.shape == "column" and len(self.columns) != 1:
            raise ValueError("a column mapping reads exactly one column")
        if (self.rank_labels is not None) != (self.shape == "ranked_rows"):
            raise ValueError("rank_labels is set on a ranked_rows mapping and nowhere else")
        if self.lands_in is not None and self.shape != "column":
            raise ValueError("only a column mapping lands in a destination")
        return self


class ImportIdentity(BaseModel):
    """The source column each destination reads, gathered from the questions' mappings: email
    matches someone, and the profile columns fill in the details entered for pending members and
    guests (and a new invited User's profile)."""

    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=1)
    first_name: str | None = None
    last_name: str | None = None
    # Used when there's no first/last pair; split at the first space.
    full_name: str | None = None
    phone: str | None = None
    # Becomes the response's submitted_at, and picks the latest row among duplicate emails.
    timestamp: str | None = None
    pronouns: str | None = None
    # A university when it's on the list and the person is a student, else an employer. For a
    # sheet with one column for both; never set together with `university` or `employer`.
    affiliation: str | None = None
    # A sheet's separate columns: each applies only when the student status fits it.
    university: str | None = None
    employer: str | None = None
    # Year in school ("Sophomore", "2nd year", "Graduate student"...); anything else is a
    # non-student.
    student_status: str | None = None
    # A year number ("3") from a column apart from the status; overrides a year the status
    # names.
    year_level: str | None = None
    major: str | None = None
    graduation_year: str | None = None
    shirt_size: str | None = None
    dietary_restriction: str | None = None


class ImportSource(BaseModel):
    """Where an import form's rows come from. Stored on Form.import_source."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["upload", "google_sheet"]
    file_type: Literal["csv", "xlsx"] | None = None
    spreadsheet_id: str | None = None
    sheet_tab: str | None = None
    # Set when the questions came from a Google Form, whose option labels are then locked.
    google_form_id: str | None = None
    # The source's column headers as last read, for the builder's column pickers. Rows are
    # never stored; every read of the source refreshes these.
    headers: list[str] = Field(default_factory=list)
    # Rows become guests, who never make an account, instead of pending members.
    as_guests: bool = False

    @model_validator(mode="after")
    def _kind_fields(self) -> Self:
        if self.kind == "upload" and (self.file_type is None or self.spreadsheet_id is not None):
            raise ValueError("an upload source has a file_type and no spreadsheet")
        if self.kind == "google_sheet" and (
            self.spreadsheet_id is None or self.sheet_tab is None or self.file_type is not None
        ):
            raise ValueError("a google_sheet source has a spreadsheet_id and sheet_tab")
        return self


class ImportSettingsRead(BaseModel):
    """An import form's source and, by field id, how each live question reads it."""

    source: ImportSource
    mappings: dict[str, ImportMapping]


class ImportSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A Google Sheet's tab, or an XLSX upload's sheet.
    sheet_tab: str | None = Field(default=None, min_length=1)
    as_guests: bool | None = None


class ImportProblem(BaseModel):
    # The spreadsheet row number (the header is row 1), or None for a problem with the source.
    row: int | None
    email: str | None = None
    message: str
    # True when the whole row was left out, not just part of its answers.
    skipped: bool = False


class ImportPerson(BaseModel):
    """One person the import writes a response for."""

    row: int
    # Null for a guest row without one.
    email: str | None
    # As the row gives it.
    name: str
    new_account: bool
    new_member: bool
    guest: bool = False
    replaces_response: bool
    # The import emails them an invitation: a new pending member, a guest who declined and is
    # being invited again, or someone already pending who was never sent one.
    invited: bool = False


class ImportHeldBack(BaseModel):
    """Someone in the source an import doesn't add or invite unless told to: a guest who declined
    their last invitation, or someone who left or whom staff removed."""

    # What `add_back` names them by: their email, or for a guest without one, their name.
    key: str
    row: int
    email: str | None
    name: str
    reason: Literal["declined", "removed", "left"]
    # Named in `add_back`. Otherwise a decliner stays a guest, and anyone else's row is skipped.
    added: bool


class ImportReport(BaseModel):
    dry_run: bool
    rows: int
    imported: int
    invited_users: int
    existing_users: int
    new_memberships: int
    overwritten_responses: int
    # The invitations the import queues (or would): sign up for an unclaimed account, sign in for
    # an active one.
    sign_up_emails: int = 0
    sign_in_emails: int = 0
    # Why a real run would be refused, saving nothing. Only on a dry run.
    refusal: str | None = None
    problems: list[ImportProblem]
    people: list[ImportPerson] = Field(default_factory=list)
    held_back: list[ImportHeldBack] = Field(default_factory=list)
    # A dry run's member-panel reads, by row, as GET /members/{id}/ would return them for the
    # members panel after the import. Only a sample of people has one.
    member_previews: dict[int, dict[str, Any]] = Field(default_factory=dict)
