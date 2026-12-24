"""Server-side filtering for the members roster.

Every filter here matches against data the roster response does *not* carry —
track statuses at a given status, lunch picks, event preferences, experience,
availability — which is why it can't live in the browser: the client would
have to be sent the whole tournament's onboarding data on every page load to
answer questions about a handful of members.

A filter is a tree of conditions (see apply_member_filter).

Each condition is an EXISTS subquery rather than a join, so a member holding
three of the named roles is returned once, not three times.
"""

from __future__ import annotations

import operator

from sqlalchemy import (
    String,
    Text,
    and_,
    cast,
    exists,
    func,
    literal,
    literal_column,
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, distinct_on
from sqlalchemy.orm import Query, aliased, joinedload

from app.core.filter_conditions import CONTAINS_OPS, FILTER_GROUP_OPS
from app.core.form.validation import TOURNAMENT_PRESET_FIELD_KEY_PATTERNS
from app.core.tournament.display_config import FIELD_KEY_NAMESPACE
from app.core.tournament.onboarding import onboarding_paths
from app.models.models import (
    Form,
    FormAnswer,
    FormField,
    FormResponse,
    MembershipPerson,
    OAuthIdentity,
    OAuthProvider,
    TournamentMembership,
    TournamentMembershipAvailability,
    TournamentMembershipEventPreference,
    TournamentMembershipLunch,
    TournamentMembershipTrackStatus,
    TournamentRole,
    TournamentTrackAssignment,
    University,
    User,
    UserCompetitionExperience,
    UserVolunteerExperience,
)
from app.schemas.tournament.display_config import FilterCondition, FilterGroup

# Sentinel accepted in the `role` filter for members holding no roles at all.
# A plain "no roles" is not expressible as a role id, and it's the one members
# a coordinator most often wants to find.
NO_ROLES = "none"

# A paired value meaning "anything in this group": any status on the track,
# any shift on it, any lunch answer.
ANY = "__any__"

# An event-preference rank condition, carried as one more value beside the
# events: "rank:{op}:{n}", e.g. "rank:le:3" for the top three.
RANK_PREFIX = "rank:"
RANK_OPS = {
    "lt": operator.lt,
    "le": operator.le,
    "eq": operator.eq,
    "ge": operator.ge,
    "gt": operator.gt,
}
_JSONPATH_RANK_OPS = {"lt": "<", "le": "<=", "eq": "==", "ge": ">=", "gt": ">"}

# A custom-response value meaning "picked Other", whatever was typed into it.
OTHER = "__other__"

# Lunch-only right-hand sentinels. "Unanswered" is the one thing an EXISTS
# over stored rows can't say by naming a value, and none/not-none exist
# because "no dietary restrictions" is an answer of "none" — a missing row
# means the member never filled the question in, which is a different member.
LUNCH_UNANSWERED = "__unanswered__"
LUNCH_NONE = "__none__"
LUNCH_NOT_NONE = "__not_none__"

# Year level values: an undergraduate year ("1".."5", where 5 means fifth or
# later, as on the profile form) or one of these.
YEAR_LEVEL_GRADUATE = "graduate"
YEAR_LEVEL_NON_STUDENT = "non_student"
MAX_YEAR_LEVEL = 5
STUDENT_STATUSES = ("Undergraduate", "Graduate")

ONBOARDING_NOT_STARTED = "not_started"
ONBOARDING_IN_PROGRESS = "in_progress"
ONBOARDING_COMPLETE = "complete"

# These overlap: an invited member, whose account was made for them and isn't claimed yet, is
# also pending until they accept.
MEMBER_STATUSES = ("member", "invited", "pending", "guest")
JOIN_METHODS = ("join_code", "public", "manual", "import")
DISCORD_LINKED = "linked"
DISCORD_NOT_LINKED = "not_linked"


def _university_short_name():
    """What the members table shows for a school: its abbreviation, else its name."""
    return func.coalesce(func.nullif(func.trim(University.abbreviation), ""), University.name)


def _lunch_clause(category: str, value: str):
    """One lunch filter value as an EXISTS (or NOT EXISTS) over this
    membership's lunch rows for `category`.

    A row only exists once the member answered, so "unanswered" is the
    absence of rows — and "none" has to be the stored string, not a missing
    row: someone who wrote "none" has told you they eat anything, someone
    with no row has told you nothing.
    """
    in_category = (TournamentMembershipLunch.membership_id == TournamentMembership.id) & (
        TournamentMembershipLunch.category == category
    )
    if value == LUNCH_UNANSWERED:
        return ~exists().where(in_category)
    if value == ANY:
        return exists().where(in_category)
    if value == LUNCH_NONE:
        return exists().where(in_category & (func.lower(TournamentMembershipLunch.value) == "none"))
    if value == LUNCH_NOT_NONE:
        return exists().where(in_category & (func.lower(TournamentMembershipLunch.value) != "none"))
    return exists().where(in_category & (TournamentMembershipLunch.value == value))


def _shift_ids_on_tracks(db, tournament, track_ids: set[int]) -> set[int]:
    """Every shift of `tournament` belonging to one of the given tracks."""
    from app.models.models import TournamentShift

    return {
        shift_id
        for (shift_id,) in db.query(TournamentShift.id).filter(
            TournamentShift.tournament_id == tournament.id,
            TournamentShift.track_id.in_(track_ids),
        )
    }


def _roles_clause(values: list[str]):
    # "roleId" or "roleId:trackId" — the role, optionally narrowed to the
    # tracks it is held on. A tournament-wide grant counts on every track
    # (the rule roles_on_track already states), so narrowing to Day 1 keeps
    # a member who holds the role across the whole tournament.
    any_scope: set[int] = set()
    by_role: dict[int, set[int]] = {}
    for value in values:
        if value == NO_ROLES:
            continue
        role_part, _, track_part = value.partition(":")
        if not role_part.isdigit():
            continue
        role_id = int(role_part)
        if track_part and track_part != ANY and track_part.isdigit():
            by_role.setdefault(role_id, set()).add(int(track_part))
        else:
            any_scope.add(role_id)

    clauses = []
    if any_scope:
        clauses.append(
            exists().where(
                (TournamentTrackAssignment.membership_id == TournamentMembership.id)
                & TournamentTrackAssignment.role_id.in_(any_scope)
            )
        )
    for role_id, track_ids in by_role.items():
        # An unnarrowed value for the same role already covers every track.
        if role_id in any_scope:
            continue
        clauses.append(
            exists().where(
                (TournamentTrackAssignment.membership_id == TournamentMembership.id)
                & (TournamentTrackAssignment.role_id == role_id)
                & (
                    TournamentTrackAssignment.tournament_track_id.in_(track_ids)
                    | TournamentTrackAssignment.is_tournament_wide
                )
            )
        )
    if NO_ROLES in values:
        clauses.append(~_holds_a_role())
    return or_(*clauses) if clauses else None


def _holds_a_role():
    return exists().where(TournamentTrackAssignment.membership_id == TournamentMembership.id)


def _tracks_clause(pairs: list[tuple[str, str]]):
    # The pairing is the point. Filtering by track and by status independently
    # would match a member confirmed on one track and declined on another,
    # which is the opposite of what was asked.
    clauses = [
        exists().where(
            (TournamentMembershipTrackStatus.membership_id == TournamentMembership.id)
            & (TournamentMembershipTrackStatus.track_id == int(track_id))
            & (true() if status == ANY else TournamentMembershipTrackStatus.status == status)
        )
        for track_id, status in pairs
        if track_id.isdigit()
    ]
    return or_(*clauses) if clauses else None


def _lunch_values_clause(pairs: list[tuple[str, str]]):
    clauses = [_lunch_clause(category, value) for category, value in pairs]
    return or_(*clauses) if clauses else None


def _parse_rank(value: str) -> tuple[str, int] | None:
    """The (op, n) of a "rank:{op}:{n}" value, or None if it isn't one."""
    if not value.startswith(RANK_PREFIX):
        return None
    op, _, n = value[len(RANK_PREFIX) :].partition(":")
    return (op, int(n)) if op in RANK_OPS and n.isdigit() else None


def _event_preferences_clause(pairs: list[tuple[str, str]]):
    # An event ranked for one track says nothing about another, so the track
    # travels with the event. A track's rank condition (see RANK_PREFIX) is
    # checked on the same row as its events, so "Anatomy ranked < 3" can't be
    # met by Anatomy unranked plus some other event at 1.
    events_by_track: dict[int, set[str]] = {}
    rank_by_track: dict[int, tuple[str, int]] = {}
    for track_id, right in pairs:
        if not track_id.isdigit():
            continue
        if right.startswith(RANK_PREFIX):
            if (rank := _parse_rank(right)) is not None:
                rank_by_track[int(track_id)] = rank
        elif right == ANY or right.isdigit():
            events_by_track.setdefault(int(track_id), set()).add(right)

    clauses = []
    # A rank alone, with no events picked, means any event at that rank.
    for track_id in events_by_track.keys() | rank_by_track.keys():
        events = events_by_track.get(track_id, {ANY})
        condition = (
            TournamentMembershipEventPreference.membership_id == TournamentMembership.id
        ) & (TournamentMembershipEventPreference.track_id == track_id)
        if ANY not in events:
            condition &= TournamentMembershipEventPreference.tournament_event_id.in_(
                [int(event_id) for event_id in events]
            )
        if track_id in rank_by_track:
            op, n = rank_by_track[track_id]
            # An unranked row's NULL rank fails every comparison.
            condition &= RANK_OPS[op](TournamentMembershipEventPreference.rank, n)
        clauses.append(exists().where(condition))
    return or_(*clauses) if clauses else None


def _shifts_clause(session, tournament, pairs: list[tuple[str, str]]):
    # "trackId:shiftId", or "trackId:__any__" for free at some point on that
    # track.
    shift_ids: set[int] = set()
    any_tracks: set[int] = set()
    for track_id, value in pairs:
        if value == ANY and track_id.isdigit():
            any_tracks.add(int(track_id))
        elif value.isdigit():
            shift_ids.add(int(value))
    if any_tracks:
        shift_ids |= _shift_ids_on_tracks(session, tournament, any_tracks)
    if not shift_ids:
        return None
    return exists().where(
        (TournamentMembershipAvailability.membership_id == TournamentMembership.id)
        & TournamentMembershipAvailability.tournament_shift_id.in_(shift_ids)
    )


def _experience_clause(model, values: list[str] | None):
    """Experience is the user's, not the membership's, so it joins through
    user_id. None for `values` asks for any experience at all."""
    condition = model.user_id == TournamentMembership.user_id
    if values is not None:
        event_ids = [int(value) for value in values if value.isdigit()]
        if not event_ids:
            return None
        condition &= model.event_id.in_(event_ids)
    return exists().where(condition)


def _on_profile(condition):
    """`condition(profile)` over the profile staff see: an accepted member's account, or what
    was entered for a guest or pending member. Aliased so each EXISTS stays correlated on its
    own row even when the name search has already joined a User into the outer query."""
    user = aliased(User)
    person = aliased(MembershipPerson)
    return or_(
        exists().where(
            (user.id == TournamentMembership.user_id)
            & TournamentMembership.accepted_at.is_not(None)
            & condition(user)
        ),
        exists().where((person.membership_id == TournamentMembership.id) & condition(person)),
    )


def _affiliation_clause(session, values: list[str] | None):
    """The text the Affiliation column shows, matched without case: one value
    covers a student at a school and a non-student working at one by the same
    name. None for `values` asks for any affiliation at all."""
    if values is None:
        school_ids = None
        names: set[str] = set()
    else:
        names = {value.strip().lower() for value in values if value.strip()}
        if not names:
            return None
        school_ids = session.query(University.id).filter(
            func.lower(_university_short_name()).in_(names)
        )

    def condition(profile):
        if school_ids is None:
            school = profile.university_id.is_not(None)
            employer = func.coalesce(func.trim(profile.employer), "") != ""
        else:
            school = profile.university_id.in_(school_ids)
            employer = func.lower(func.trim(profile.employer)).in_(names)
        return or_(
            profile.student_status.in_(STUDENT_STATUSES) & school,
            (profile.student_status == "Non-Student") & employer,
        )

    return _on_profile(condition)


def _assignments_clause(track: str | None, values: list[str] | None):
    """Staffed on `track`: on one of the named events, or at all for None."""
    if not (track and track.isdigit()):
        return None
    condition = (TournamentTrackAssignment.membership_id == TournamentMembership.id) & (
        TournamentTrackAssignment.tournament_track_id == int(track)
    )
    if values is not None:
        event_ids = [int(value) for value in values if value.isdigit()]
        if not event_ids:
            return None
        condition &= TournamentTrackAssignment.tournament_event_id.in_(event_ids)
    return exists().where(condition)


def _year_levels_clause(values: list[str]):
    def year_clauses(profile) -> list:
        clauses = []
        for value in values:
            if value == YEAR_LEVEL_GRADUATE:
                clauses.append(profile.student_status == "Graduate")
            elif value == YEAR_LEVEL_NON_STUDENT:
                clauses.append(profile.student_status == "Non-Student")
            elif value.isdigit() and 1 <= int(value) <= MAX_YEAR_LEVEL:
                year = int(value)
                level = profile.year_level
                clauses.append(
                    (profile.student_status == "Undergraduate")
                    & (level >= year if year == MAX_YEAR_LEVEL else level == year)
                )
        return clauses

    if not year_clauses(User):
        return None
    return _on_profile(lambda profile: or_(*year_clauses(profile)))


def _status_clause(values: list[str]):
    user = aliased(User)
    pending = TournamentMembership.accepted_at.is_(None) & ~TournamentMembership.is_guest
    clauses = {
        "member": TournamentMembership.accepted_at.is_not(None),
        "invited": pending
        & exists().where((user.id == TournamentMembership.user_id) & (user.status == "invited")),
        "pending": pending,
        "guest": TournamentMembership.is_guest,
        "declined": TournamentMembership.declined_at.is_not(None),
    }
    chosen = [clauses[value] for value in values if value in clauses]
    return or_(*chosen) if chosen else None


def _join_method_clause(values: list[str]):
    methods = [value for value in values if value in JOIN_METHODS]
    if not methods:
        return None
    return TournamentMembership.source.in_(methods)


def _discord_clause(values: list[str]):
    # A pending member's account is theirs until they accept, so it reads as not linked,
    # as the roster shows it.
    linked = TournamentMembership.accepted_at.is_not(None) & exists().where(
        (OAuthIdentity.user_id == TournamentMembership.user_id)
        & (OAuthIdentity.provider == OAuthProvider.discord)
    )
    chosen = {DISCORD_LINKED: linked, DISCORD_NOT_LINKED: ~linked}
    clauses = [chosen[value] for value in values if value in chosen]
    return or_(*clauses) if clauses else None


DISCORD_SERVER_STATES = ("not_joined", "joined", "verified")


def _discord_server_clause(group: str | None, values: list[str]):
    """The member's state in the track's server, as the roster shows it: only linked, accepted
    members have one, and only in a server that's built with the bot still in it."""
    from app.models.discord import DiscordGuildLink, DiscordGuildMember

    if not (group and group.isdigit()):
        return None
    wanted = [value for value in values if value in DISCORD_SERVER_STATES]
    if not wanted:
        return None
    link_id = (
        select(DiscordGuildLink.id)
        .where(
            DiscordGuildLink.track_id == int(group),
            DiscordGuildLink.built_at.is_not(None),
            DiscordGuildLink.bot_removed_at.is_(None),
        )
        .scalar_subquery()
    )

    def in_server(verified: bool | None):
        clause = DiscordGuildMember.link_id == link_id
        if verified is not None:
            clause &= DiscordGuildMember.verified.is_(verified)
        return exists().where(
            clause
            & (
                cast(DiscordGuildMember.discord_user_id, String)
                == OAuthIdentity.provider_account_id
            )
        )

    chosen = {
        "not_joined": link_id.is_not(None) & ~in_server(None),
        "joined": in_server(False),
        "verified": in_server(True),
    }
    return TournamentMembership.accepted_at.is_not(None) & exists().where(
        (OAuthIdentity.user_id == TournamentMembership.user_id)
        & (OAuthIdentity.provider == OAuthProvider.discord)
        & or_(*(chosen[value] for value in wanted))
    )


# ---------------------------------------------------------------------------
# Custom responses
#
# "field_key:{key}" filters a member's latest answer to that key, across every
# form whose answers are on record, the same answer the members table shows.
# Forms may ask one key as different question types, so each operator matches
# the answers it can read and skips the rest.
# ---------------------------------------------------------------------------
_CHOICE_TYPES = (
    "single_select_radio",
    "single_select_dropdown",
    "multi_select_checkbox",
    "ranked_choice",
)
_TEXT_TYPES = ("short_text", "long_text")
_UNANSWERED_VALUES = ("null", '""', "[]", "{}")


def custom_field_key(field: str) -> str | None:
    """The form field key a custom-response filter field names, or None."""
    if not field.startswith(FIELD_KEY_NAMESPACE):
        return None
    return field[len(FIELD_KEY_NAMESPACE) :] or None


def is_custom_field_key(key: str) -> bool:
    """Whether answers to `key` are custom responses rather than a preset's own data."""
    return not any(pattern.match(key) for pattern in TOURNAMENT_PRESET_FIELD_KEY_PATTERNS)


def _latest_answers(ctx: _Context, key: str):
    """Each member's latest answer to `key`, as get_custom_form_answers_bulk picks it."""
    # saves_to_account reads import_mapping in Python, so the eligible fields are found first.
    field_ids = [
        field.id
        for field in ctx.session.query(FormField)
        .join(Form, FormField.form_id == Form.id)
        .filter(
            Form.tournament_id == ctx.tournament.id,
            Form.answers_on_record(),
            FormField.field_key == key,
        )
        if not field.saves_to_account
    ]
    answers = (
        ctx.session.query(
            FormResponse.membership_id.label("membership_id"),
            cast(FormAnswer.value, JSONB).label("value"),
            func.coalesce(FormAnswer.question_type, FormField.question_type).label("question_type"),
        )
        .join(FormField, FormAnswer.field_id == FormField.id)
        .join(FormResponse, FormAnswer.response_id == FormResponse.id)
        .filter(FormAnswer.field_id.in_(field_ids), FormResponse.membership_id.is_not(None))
        .ext(distinct_on(FormResponse.membership_id))
        .order_by(FormResponse.membership_id, FormAnswer.answered_at.desc())
    )
    return answers.subquery()


def _path_exists(value, path: str, variables: dict | None = None):
    # Paths are built here from constants only; values travel in `variables`.
    args = [value, literal_column(f"'{path}'::jsonpath")]
    if variables is not None:
        args.append(literal(variables, JSONB))
    return func.jsonb_path_exists(*args)


def _picked_clause(value, question_type, values: list[str], rank: tuple[str, int] | None):
    """A choice answer picked one of `values` (option values, or OTHER), at `rank` if given.

    The rank is checked on the same pick, so "Chem Lab in the top 2" isn't met by Chem Lab at 4
    and another option at 1."""
    options = [v for v in values if v != OTHER]

    def pick(item: str) -> str:
        tests = []
        if options:
            tests.append(f"(!exists({item}.text) && {item}.value == $options)")
        if OTHER in values:
            tests.append(f"exists({item}.text)")
        picked = f"exists({item}.option_id)"
        return f"{picked} && ({' || '.join(tests)})" if tests else picked

    variables: dict = {"options": options}
    if rank is not None:
        op, n = rank
        variables["n"] = n
        return (question_type == "ranked_choice") & _path_exists(
            value,
            f"lax $.keyvalue() ? ({pick('@.value')} && @.key.double() {_JSONPATH_RANK_OPS[op]} $n)",
            variables,
        )
    # A single pick is the answer itself, a checkbox's are its items and a ranking's are its
    # values; each path finds nothing in the other shapes.
    return question_type.in_(_CHOICE_TYPES) & or_(
        _path_exists(value, f"lax $ ? ({pick('@')})", variables),
        _path_exists(value, f"lax $.* ? ({pick('@')})", variables),
    )


def _text_is_clause(value, question_type, values: list[str]):
    wanted = {v.strip().lower() for v in values if v != OTHER and not v.startswith(RANK_PREFIX)}
    if not wanted:
        return None
    return question_type.in_(_TEXT_TYPES) & func.lower(
        func.trim(value.op("#>>")(literal_column("'{}'::text[]")))
    ).in_(wanted)


def _text_contains_clause(value, needle: str):
    """A text answer, or the text typed into an Other pick, contains `needle`, ignoring case."""
    needle = needle.strip().lower()

    def contains(text):
        return func.strpos(func.lower(text), needle) > 0

    other_text = func.jsonb_path_query(
        value, literal_column("'lax $.text'::jsonpath")
    ).column_valued("other_text")
    return or_(
        (func.jsonb_typeof(value) == "string")
        & contains(value.op("#>>")(literal_column("'{}'::text[]"))),
        exists(
            select(literal(1)).where(contains(other_text.op("#>>")(literal_column("'{}'::text[]"))))
        ),
    )


def _custom_answer_clause(ctx: _Context, key: str, op: str, values: list[str]):
    latest = _latest_answers(ctx, key)
    value, question_type = latest.c.value, latest.c.question_type

    def members(predicate):
        if predicate is None:
            return None
        return TournamentMembership.id.in_(select(latest.c.membership_id).where(predicate))

    if op in ("empty", "not_empty"):
        answered = members(cast(value, Text).not_in(_UNANSWERED_VALUES))
        return ~answered if op == "empty" else answered

    if op in CONTAINS_OPS:
        needles = [v for v in values if v.strip()]
        if not needles:
            return None
        if op == "contains_all_of":
            return and_(*(members(_text_contains_clause(value, n)) for n in needles))
        matched = members(or_(*(_text_contains_clause(value, n) for n in needles)))
        return ~matched if op == "contains_none_of" else matched

    rank = next((r for v in values if (r := _parse_rank(v)) is not None), None)
    picked = [v for v in values if not v.startswith(RANK_PREFIX)]

    def any_of(chosen: list[str]):
        if not chosen and rank is None:
            return None
        clauses = [_picked_clause(value, question_type, chosen, rank)]
        if rank is None and (text_is := _text_is_clause(value, question_type, chosen)) is not None:
            clauses.append(text_is)
        return members(or_(*clauses))

    if op == "all_of":
        each = [clause for v in picked if (clause := any_of([v])) is not None]
        return and_(*each) if each else None
    clause = any_of(picked)
    if clause is None:
        return None
    return ~clause if op == "none_of" else clause


# ---------------------------------------------------------------------------
# Filter conditions
#
# The roster's filter is a FilterGroup (see filter_conditions.py). Paired
# fields name their track or lunch category in `group`; the rest take none.
# ---------------------------------------------------------------------------
PAIRED_FIELDS = frozenset({"track", "assigned", "lunch", "event_pref", "shift", "discord_server"})
_ANY_NONE = frozenset({"any_of", "none_of"})
_ALL_OPS = _ANY_NONE | {"empty", "not_empty"}
# "Has every one of", for fields a member can hold several values of at once.
_MANY_OPS = _ALL_OPS | {"all_of"}
ROSTER_FIELD_OPS: dict[str, frozenset[str]] = {
    "role": _MANY_OPS,
    "track": _ALL_OPS,
    "assigned": _MANY_OPS,
    "lunch": _ALL_OPS,
    "event_pref": _ALL_OPS,
    "shift": _ALL_OPS,
    "competition_event": _MANY_OPS,
    "volunteer_event": _MANY_OPS,
    "affiliation": _ALL_OPS,
    "age": _ANY_NONE,
    "year_level": _ANY_NONE,
    "onboarding": _ANY_NONE,
    "status": _ANY_NONE,
    "join_method": _ANY_NONE,
    "discord": frozenset({"any_of"}),
    # Only any_of: negating would match members with no state at all, which the roster shows as
    # nothing rather than as a state.
    "discord_server": frozenset({"any_of"}),
}
CUSTOM_FIELD_OPS = _MANY_OPS | CONTAINS_OPS


# Experience rows exist only on an account, so a member pending on their own account (whose
# profile staff can't see) reads as having none: negated conditions (empty, none_of) match them.
# Affiliation and year level go through _on_profile instead.
_PROFILE_FIELDS = frozenset({"competition_event", "volunteer_event"})


def _accepted_only(field: str, clause):
    if clause is None or field not in _PROFILE_FIELDS:
        return clause
    return clause & TournamentMembership.accepted_at.is_not(None)


def roster_condition_problem(condition: FilterCondition) -> str | None:
    """Why the roster can't apply `condition`, or None if it can."""
    if (key := custom_field_key(condition.field)) is not None:
        if not is_custom_field_key(key):
            return f"Unknown filter '{condition.field}'"
        ops = CUSTOM_FIELD_OPS
    else:
        ops = ROSTER_FIELD_OPS.get(condition.field)
    if ops is None:
        return f"Unknown filter '{condition.field}'"
    if condition.op not in ops:
        return f"Filter '{condition.field}' does not take '{condition.op}'"
    if (condition.field in PAIRED_FIELDS) != bool(condition.group):
        needs = "needs" if condition.field in PAIRED_FIELDS else "takes no"
        return f"Filter '{condition.field}' {needs} a group"
    return None


class _Context:
    """What evaluating one filter needs beyond the conditions themselves, with
    the Python-side matches (age, onboarding) computed at most once."""

    def __init__(self, session, tournament):
        self.session = session
        self.tournament = tournament
        self._members: list[TournamentMembership] | None = None
        self.paths: dict | None = None

    def _all_members(self) -> list[TournamentMembership]:
        if self._members is None:
            self._members = (
                self.session.query(TournamentMembership)
                .options(joinedload(TournamentMembership.user))
                .filter(TournamentMembership.tournament_id == self.tournament.id)
                .all()
            )
        return self._members

    def derived_ids(self, field: str, values: list[str]) -> set[int]:
        """Age flags and onboarding are derived, not stored, so they're worked
        out for every member and the matches folded back in as ids."""
        members = self._all_members()
        if field == "age":
            return {m.id for m in filter_age_flags(members, values)}
        if self.paths is None:
            self.paths = onboarding_paths(self.session, self.tournament.id, [m.id for m in members])
        return {m.id for m in filter_onboarding(members, values, self.paths)}


def _present_clause(ctx: _Context, field: str, group: str | None):
    """The member has something for `field` (in `group`, for a paired one)."""
    if field == "role":
        return _holds_a_role()
    if field == "competition_event":
        return _experience_clause(UserCompetitionExperience, None)
    if field == "volunteer_event":
        return _experience_clause(UserVolunteerExperience, None)
    if field == "affiliation":
        return _affiliation_clause(ctx.session, None)
    if field == "assigned":
        return _assignments_clause(group, None)
    if field == "lunch":
        return _lunch_clause(group or "", ANY)
    if not (group and group.isdigit()):
        return None
    track_id = int(group)
    if field == "track":
        return exists().where(
            (TournamentMembershipTrackStatus.membership_id == TournamentMembership.id)
            & (TournamentMembershipTrackStatus.track_id == track_id)
        )
    if field == "event_pref":
        return exists().where(
            (TournamentMembershipEventPreference.membership_id == TournamentMembership.id)
            & (TournamentMembershipEventPreference.track_id == track_id)
        )
    if field == "shift":
        shift_ids = _shift_ids_on_tracks(ctx.session, ctx.tournament, {track_id})
        return exists().where(
            (TournamentMembershipAvailability.membership_id == TournamentMembership.id)
            & TournamentMembershipAvailability.tournament_shift_id.in_(shift_ids)
        )
    return None


def _values_clause(ctx: _Context, field: str, group: str | None, values: list[str]):
    """The member matches any of `values`; None when nothing usable was named."""
    if not values:
        return None
    pairs = [(group or "", value) for value in values]
    match field:
        case "role":
            return _roles_clause(values)
        case "track":
            return _tracks_clause(pairs)
        case "lunch":
            return _lunch_values_clause(pairs)
        case "event_pref":
            return _event_preferences_clause(pairs)
        case "shift":
            return _shifts_clause(ctx.session, ctx.tournament, pairs)
        case "assigned":
            return _assignments_clause(group, values)
        case "competition_event":
            return _experience_clause(UserCompetitionExperience, values)
        case "volunteer_event":
            return _experience_clause(UserVolunteerExperience, values)
        case "affiliation":
            return _affiliation_clause(ctx.session, values)
        case "year_level":
            return _year_levels_clause(values)
        case "status":
            return _status_clause(values)
        case "join_method":
            return _join_method_clause(values)
        case "discord":
            return _discord_clause(values)
        case "discord_server":
            return _discord_server_clause(group, values)
        case "age" | "onboarding":
            return TournamentMembership.id.in_(ctx.derived_ids(field, values))
    return None


def _condition_clause(ctx: _Context, condition: FilterCondition):
    if roster_condition_problem(condition) is not None:
        return None
    if (key := custom_field_key(condition.field)) is not None:
        return _custom_answer_clause(ctx, key, condition.op, condition.values)
    if condition.op in ("empty", "not_empty"):
        present = _accepted_only(
            condition.field, _present_clause(ctx, condition.field, condition.group)
        )
        if present is None:
            return None
        return ~present if condition.op == "empty" else present
    if condition.op == "all_of":
        each = [
            clause
            for value in condition.values
            if (clause := _values_clause(ctx, condition.field, condition.group, [value]))
            is not None
        ]
        return _accepted_only(condition.field, and_(*each)) if each else None
    clause = _accepted_only(
        condition.field, _values_clause(ctx, condition.field, condition.group, condition.values)
    )
    if clause is None:
        return None
    return ~clause if condition.op == "none_of" else clause


def _group_clause(ctx: _Context, group: FilterGroup, *, nested: bool = False):
    if group.op not in FILTER_GROUP_OPS:
        return None
    clauses = []
    for item in group.conditions:
        if isinstance(item, FilterCondition):
            clause = _condition_clause(ctx, item)
        else:
            clause = None if nested else _group_clause(ctx, item, nested=True)
        if clause is not None:
            clauses.append(clause)
    if not clauses:
        return None
    return or_(*clauses) if group.op == "or" else and_(*clauses)


def apply_member_filter(query: Query, tournament, group: FilterGroup) -> tuple[Query, dict | None]:
    """Narrows a TournamentMembership query by a roster filter. Also returns
    every member's onboarding_paths when an onboarding condition computed
    them, else None.

    Lenient, like the paired values: a condition the roster can't apply (a
    field or operator a later release dropped) is skipped rather than failing
    the load, and a group left with nothing to apply narrows nothing."""
    ctx = _Context(query.session, tournament)
    clause = _group_clause(ctx, group)
    return (query if clause is None else query.filter(clause)), ctx.paths


def filter_age_flags(memberships: list, age_flags: list[str] | None) -> list:
    """Keeps only members matching the requested age flags.

    Applied in Python rather than SQL because is_over_18/is_over_21 are hybrid
    properties computed from the user's date of birth against the tournament's
    start date — there's no column to filter on.

    Gated exactly as gate_age_flags gates the response: the tournament must
    collect that flag and the member must have consented. Filtering on the raw
    property instead would leak what consent withheld — a member who hasn't
    consented would still appear in a "21+" list, which tells you their flag as surely as
    printing it. It also read as a plain bug, since the row then rendered
    "21+ Unknown" (the response omits the value) inside a 21+ filter.

    A member whose flag is unknown never matches: "show me the 21+ volunteers"
    must not return someone who might not be.
    """
    if not age_flags:
        return memberships

    def matches(membership) -> bool:
        if membership.age_consented_at is None or membership.is_pending:
            return False
        tournament = membership.tournament
        flags = (
            ("18", tournament.collect_is_over_18, membership.is_over_18),
            ("21", tournament.collect_is_over_21, membership.is_over_21),
        )
        # `is True` / `is False`: an unknown flag is neither over nor under.
        for age, collected, over in flags:
            if not collected:
                continue
            if f"over_{age}" in age_flags and over is True:
                return True
            if f"under_{age}" in age_flags and over is False:
                return True
        return False

    return [m for m in memberships if matches(m)]


def filter_onboarding(memberships: list, states: list[str], paths: dict) -> list:
    """Keeps members whose onboarding is in one of `states`: "not_started",
    "in_progress" or "complete", given each member's onboarding_paths.
    Unknown states are dropped, like any unresolvable filter value.

    In Python, like filter_age_flags: a member's path depends on which steps
    their roles qualify them for, so there's no stored progress to query. A
    member with no steps owes nothing, so counts as complete.
    """
    wanted = set(states) & {ONBOARDING_NOT_STARTED, ONBOARDING_IN_PROGRESS, ONBOARDING_COMPLETE}
    if not wanted:
        return memberships

    def state(path) -> str:
        done = sum(step.completed for step in path)
        if done == len(path):
            return ONBOARDING_COMPLETE
        return ONBOARDING_IN_PROGRESS if done else ONBOARDING_NOT_STARTED

    return [m for m in memberships if state(paths[m.id]) in wanted]


def build_filter_options(db, tournament) -> dict:
    """Everything the roster's filter modal offers, derived from what this
    tournament actually holds.

    Every paired filter comes back as groups (a track or lunch category),
    each carrying its own options, since a condition picks its group first.

    Sources are the catalogs wherever one exists — tracks, shifts and events
    are authoritative even when nobody has answered about them yet (a track
    with no answers is exactly how you find the members who owe one), and
    lunch options come from the lunch question's own config rather than from
    submitted rows. Only experience falls back to submitted data: offering
    every canonical event when three are mentioned makes the picker useless.
    """
    from sqlalchemy import func

    from app.core.discord.guild_members import roster_links
    from app.core.form.validation import (
        EVENT_PREFERENCE_FIELD_KEY_PATTERN,
        LUNCH_FIELD_KEY_PATTERN,
        LUNCH_FREE_TEXT_QUESTION_TYPES,
    )
    from app.core.tournament.display_config import unslug
    from app.core.tournament.tracks import track_event_ids
    from app.models.models import (
        Event,
        Form,
        FormField,
        TournamentEvent,
        TournamentForm,
        TournamentShift,
        TournamentTrack,
    )

    def scoped(model):
        return (
            db.query(model)
            .join(TournamentMembership, model.membership_id == TournamentMembership.id)
            .filter(TournamentMembership.tournament_id == tournament.id)
        )

    fields = (
        db.query(FormField)
        .join(Form, FormField.form_id == Form.id)
        .filter(Form.tournament_id == tournament.id)
        .order_by(FormField.order)
        .all()
    )

    tracks = [
        {"value": str(track.id), "label": track.name}
        for track in db.query(TournamentTrack)
        .filter(
            TournamentTrack.tournament_id == tournament.id, TournamentTrack.is_archived == False
        )
        .order_by(TournamentTrack.name)
    ]

    # Grouped by track: shift names repeat across tracks ("Impound" on both
    # days), and two sites can run the same Saturday.
    track_names = {t["value"]: t["label"] for t in tracks}
    shift_days: dict[str, dict] = {}
    for shift in (
        db.query(TournamentShift)
        .filter(TournamentShift.tournament_id == tournament.id)
        .order_by(TournamentShift.start)
    ):
        key = str(shift.track_id)
        # track_names holds live tracks only — a pending-delete one is not
        # something to filter by.
        if key not in track_names:
            continue
        group = shift_days.setdefault(
            key,
            {"value": key, "label": track_names[key], "options": []},
        )
        group["options"].append(
            {
                "value": str(shift.id),
                "label": f"{shift.label} ({_local_time(tournament, shift.start)}-{_local_time(tournament, shift.end)})",
            }
        )

    lunch_categories = _lunch_groups(
        db,
        fields,
        scoped,
        unslug,
        LUNCH_FIELD_KEY_PATTERN,
        LUNCH_FREE_TEXT_QUESTION_TYPES,
    )

    # Every tournament event, not just the ones somebody ranked — the filter
    # is as often used to find who *didn't* pick an event.
    # "Boomilever C", not "Boomilever (C)" — the division is part of the
    # event's name here rather than an aside about it, the same way the
    # client's eventNameWithDivision reads it. Name alone can't identify a
    # row: the same event usually runs in two divisions.
    event_options = [
        {
            "value": str(event_id),
            "label": f"{name or 'Unknown event'}{f' {division}' if division else ''}",
        }
        # func.coalesce is the SQL form of TournamentEvent.display_name:
        # `name` is only set on custom events, so a catalog-linked one takes
        # its name off the joined Event row.
        for event_id, name, division in db.query(
            TournamentEvent.id,
            func.coalesce(TournamentEvent.name, Event.name),
            TournamentEvent.division,
        )
        .outerjoin(Event, TournamentEvent.event_id == Event.id)
        .filter(TournamentEvent.tournament_id == tournament.id)
        # By division too, now that it ends the label: the two Chess rows
        # would otherwise sit in whatever order the rows came back in.
        .order_by(func.coalesce(TournamentEvent.name, Event.name), TournamentEvent.division)
    ]
    pref_track_ids = {
        match.group(1)
        for match in (EVENT_PREFERENCE_FIELD_KEY_PATTERN.match(field.field_key) for field in fields)
        if match
    }
    # A question can be deleted after members answered it; the answers stay
    # filterable, so the stored tracks are unioned in rather than lost.
    stored_prefs = (
        scoped(TournamentMembershipEventPreference)
        .with_entities(
            TournamentMembershipEventPreference.track_id,
            TournamentMembershipEventPreference.tournament_event_id,
        )
        .distinct()
        .all()
    )
    pref_track_ids |= {str(track_id) for track_id, _ in stored_prefs}
    # Live tracks only, like every other group here.
    pref_track_ids &= set(track_names)

    def events_on(track_id: str) -> list[dict]:
        # The question's own rule (validate_event_preference_options), plus
        # anything already ranked there, so an answer outlives its event
        # leaving the track.
        allowed = (
            {str(e) for e in track_event_ids(db, int(track_id))} if track_id.isdigit() else set()
        )
        allowed |= {str(e) for t, e in stored_prefs if str(t) == track_id}
        return [option for option in event_options if option["value"] in allowed]

    event_preferences = [
        {
            "value": track_id,
            "label": track_names.get(track_id, "Unknown track"),
            "options": events_on(track_id),
        }
        for track_id in sorted(pref_track_ids, key=lambda t: track_names.get(t, ""))
    ]

    member_user_ids = (
        db.query(TournamentMembership.user_id)
        .filter(
            TournamentMembership.tournament_id == tournament.id,
            TournamentMembership.accepted_at.is_not(None),
        )
        .subquery()
    )

    def experience_events(model):
        return [
            {"value": str(event_id), "label": name}
            for event_id, name in db.query(model.event_id, Event.name)
            .distinct()
            .join(Event, model.event_id == Event.id)
            .filter(model.user_id.in_(db.query(member_user_ids.c.user_id)))
            .order_by(Event.name)
        ]

    # Only what members have entered: every university in the catalog would
    # make the picker useless, as with experience. Spellings differing only in
    # case or spacing are one option, labelled as the school spells it.
    members = db.query(User).filter(User.id.in_(db.query(member_user_ids.c.user_id)))
    school_names = (
        members.filter(User.student_status.in_(STUDENT_STATUSES))
        .join(University, User.university_id == University.id)
        .with_entities(_university_short_name())
        .distinct()
    )
    employer_names = (
        members.filter(User.student_status == "Non-Student")
        .with_entities(func.trim(User.employer))
        .distinct()
    )
    people = db.query(MembershipPerson).filter(MembershipPerson.tournament_id == tournament.id)
    person_school_names = (
        people.filter(MembershipPerson.student_status.in_(STUDENT_STATUSES))
        .join(University, MembershipPerson.university_id == University.id)
        .with_entities(_university_short_name())
        .distinct()
    )
    person_employer_names = (
        people.filter(MembershipPerson.student_status == "Non-Student")
        .with_entities(func.trim(MembershipPerson.employer))
        .distinct()
    )
    affiliations: dict[str, str] = {}
    for (name,) in [*school_names, *employer_names, *person_school_names, *person_employer_names]:
        if name:
            affiliations.setdefault(name.lower(), name)

    sources = {
        source
        for (source,) in db.query(TournamentMembership.source)
        .filter(TournamentMembership.tournament_id == tournament.id)
        .distinct()
    }

    custom_fields = _custom_field_groups(db, tournament, unslug)

    # Roles aren't here: the members page already holds the tournament's role
    # list for the roles editor, so refetching it would be a second source.
    discord_server_tracks = {str(link.track_id) for link in roster_links(db, tournament.id)}
    return {
        "tracks": tracks,
        "discord_servers": [track for track in tracks if track["value"] in discord_server_tracks],
        "shift_days": list(shift_days.values()),
        "lunch_categories": lunch_categories,
        "custom_fields": custom_fields,
        "event_preferences": event_preferences,
        # Per track, the events someone can be assigned to there.
        "assignments": [
            {"value": track["value"], "label": track["label"], "options": events_on(track["value"])}
            for track in tracks
        ],
        "competition_events": experience_events(UserCompetitionExperience),
        "volunteer_events": experience_events(UserVolunteerExperience),
        "affiliations": [
            {"value": name, "label": name} for _, name in sorted(affiliations.items())
        ],
        # The ways anyone here joined, in a fixed order.
        "join_methods": [method for method in JOIN_METHODS if method in sources],
        "collect_is_over_18": bool(tournament.collect_is_over_18),
        "collect_is_over_21": bool(tournament.collect_is_over_21),
        # The steps onboarding_paths counts: live ones, and archived ones
        # that may still have answers.
        "has_onboarding": db.query(TournamentForm.form_id)
        .join(Form, TournamentForm.form_id == Form.id)
        .filter(
            TournamentForm.tournament_id == tournament.id,
            TournamentForm.is_onboarding == True,
            Form.status.in_(["published", "archived"]),
        )
        .first()
        is not None,
    }


def _local_time(tournament, moment) -> str:
    """ "7:00 AM" in the tournament's own timezone, for a shift's picker label."""
    from zoneinfo import ZoneInfo

    local = moment.astimezone(ZoneInfo(tournament.timezone))
    return f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def _lunch_groups(db, fields, scoped, unslug, lunch_pattern, free_text_types) -> list[dict]:
    """Lunch categories, each carrying the values it can be filtered on.

    Options come from the lunch question's own config, so a choice nobody
    picked is still offerable. A free-text lunch question has no options at
    all, so the only thing worth asking of it is whether the member answered
    — plus, for dietary restrictions, whether the answer was "none", which is
    a real answer and not the same as never having filled it in.
    """

    # `free_text` starts False so a category whose question is gone still
    # offers its stored answers — only a question we can see is free text
    # suppresses them, since listing every distinct essay is no picker at all.
    def group_for(category: str) -> dict:
        return groups.setdefault(
            category,
            {
                "value": category,
                "label": unslug(category),
                "options": [],
                "free_text": False,
            },
        )

    def add_option(group: dict, value: str, label: str) -> None:
        if value and all(existing["value"] != value for existing in group["options"]):
            group["options"].append({"value": value, "label": label or value})

    groups: dict[str, dict] = {}
    for field in fields:
        match = lunch_pattern.match(field.field_key)
        if not match:
            continue
        group = group_for(match.group(2))
        if field.question_type in free_text_types:
            # Only when nothing else on this category offers choices — a
            # category can be asked twice, once each way.
            group["free_text"] = not group["options"]
            continue
        group["free_text"] = False
        # The stored lunch value is the option's `value` snapshot (see
        # sync_lunch's call site), not its id — so that's what the filter
        # compares against.
        for option in (field.config or {}).get("options", []):
            # A lunch option's `value` is always the TD-typed string (the
            # list[int] shape PlainOption also allows is for entity-backed
            # keys, which lunch never is) — anything else isn't filterable.
            value = option.get("value")
            if not option.get("is_archived") and isinstance(value, str):
                add_option(group, value, option.get("label"))

    # Answers outlive the question that collected them — a deleted or re-keyed
    # lunch question would otherwise take its stored values out of the filter
    # with it.
    stored: dict[str, set[str]] = {}
    for category, value in (
        scoped(TournamentMembershipLunch)
        .with_entities(TournamentMembershipLunch.category, TournamentMembershipLunch.value)
        .distinct()
        .order_by(TournamentMembershipLunch.category, TournamentMembershipLunch.value)
    ):
        stored.setdefault(category, set()).add(value)
        group = group_for(category)
        if not group["free_text"]:
            add_option(group, value, value)

    for category, group in groups.items():
        # Answered or not is the is-empty / is-not-empty operator, not an option.
        sentinels = []
        # "None" only means something where it's an answer someone can give —
        # a dietary-restrictions question, or a category already holding one.
        # On "Protein" it would just be noise.
        if _looks_dietary(category) or any(v.lower() == "none" for v in stored.get(category, ())):
            sentinels = [
                {"value": LUNCH_NONE, "label": "None"},
                {"value": LUNCH_NOT_NONE, "label": "Not none"},
            ]
        group["options"] = sentinels + group["options"]
        group.pop("free_text")

    return [groups[category] for category in sorted(groups)]


def _custom_field_groups(db, tournament, unslug) -> list[dict]:
    """Each custom response key with the question types it was asked as and, for choice questions,
    its options merged by stored value under the newest form's label."""
    groups: dict[str, dict] = {}
    for field in (
        db.query(FormField)
        .join(Form, FormField.form_id == Form.id)
        .filter(
            Form.tournament_id == tournament.id,
            Form.answers_on_record(),
        )
        .order_by(Form.created_at, FormField.order)
    ):
        if field.saves_to_account or not is_custom_field_key(field.field_key):
            continue
        group = groups.setdefault(
            field.field_key,
            {
                "value": field.field_key,
                "label": unslug(field.field_key),
                "question_types": [],
                "options": {},
                "has_other": False,
            },
        )
        if field.question_type not in group["question_types"]:
            group["question_types"].append(field.question_type)
        if field.question_type not in _CHOICE_TYPES:
            continue
        for option in (field.config or {}).get("options", []):
            if option.get("is_other"):
                group["has_other"] = True
            elif isinstance(option.get("value"), str):
                group["options"][option["value"]] = option.get("label") or option["value"]
    return [
        {
            **group,
            "options": [{"value": v, "label": label} for v, label in group["options"].items()],
        }
        for _, group in sorted(groups.items())
    ]


def _looks_dietary(category: str) -> bool:
    return any(word in category for word in ("dietary", "restriction", "allerg"))


def apply_role_bounds(
    query: Query,
    db,
    *,
    role_id: int | None = None,
    exclude_role_id: int | None = None,
    max_rank: int | None = None,
) -> Query:
    """Narrow the roster by role, for the roles editor's member lists.

    - `role_id` keeps only members holding that role.
    - `exclude_role_id` drops members who already hold it.
    - `max_rank` drops members whose highest-authority role ties or outranks that rank (lower
      number, more authority), so a picker never offers someone validate_role_action would reject.
    """
    if role_id is not None:
        held_role = db.query(TournamentTrackAssignment.membership_id).filter(
            TournamentTrackAssignment.role_id == role_id
        )
        query = query.filter(TournamentMembership.id.in_(held_role))
    if exclude_role_id is not None:
        held_by_role = db.query(TournamentTrackAssignment.membership_id).filter(
            TournamentTrackAssignment.role_id == exclude_role_id
        )
        query = query.filter(TournamentMembership.id.notin_(held_by_role))
    if max_rank is not None:
        # Members with no roles have no authority and always pass. Members
        # with roles are kept only if their highest-authority (lowest rank
        # number) role is strictly less authoritative than max_rank.
        outranks_or_ties = (
            db.query(TournamentTrackAssignment.membership_id)
            .join(TournamentRole, TournamentRole.id == TournamentTrackAssignment.role_id)
            .group_by(TournamentTrackAssignment.membership_id)
            .having(func.min(TournamentRole.rank) <= max_rank)
        )
        query = query.filter(TournamentMembership.id.notin_(outranks_or_ties))
    return query
