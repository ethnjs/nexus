"""The audit log's filters: the fields its Activity and Emails tabs offer, as SQL."""

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, SQLColumnExpression, or_

from app.core.filter_conditions import filter_clause
from app.schemas.tournament.display_config import FilterCondition, FilterGroup

ACTIVITY_FILTER_KEYS = frozenset({"action", "person", "date"})
EMAIL_FILTER_KEYS = frozenset({"status", "purpose", "person", "date"})
ADMIN_EMAIL_FILTER_KEYS = frozenset({"status", "kind", "tournament", "person", "date"})

# An expression for each field.
FilterColumns = Mapping[str, SQLColumnExpression[Any]]


def audit_filter_clause(
    group: FilterGroup, columns: FilterColumns, zone: ZoneInfo
) -> ColumnElement[bool] | None:
    """`group` over `columns`, which must have each of its fields. Days start at midnight in
    `zone`. None when it has nothing to apply, such as an operator its field doesn't
    take."""
    return filter_clause(group, lambda condition: _condition(condition, columns, zone))


def _condition(
    condition: FilterCondition, columns: FilterColumns, zone: ZoneInfo
) -> ColumnElement[bool] | None:
    column = columns[condition.field]
    if condition.field == "date":
        return _date_condition(condition, column, zone)
    values: list[Any] = condition.values
    if condition.field in ("person", "tournament"):
        values = [int(value) for value in values if value.isdecimal()]
    if not values:
        return None
    if condition.op == "any_of":
        return column.in_(values)
    if condition.op == "none_of":
        # A row with no value, such as an entry whose actor was deleted, is none of these.
        return or_(column.is_(None), column.not_in(values))
    return None


def _date_condition(
    condition: FilterCondition, column: SQLColumnExpression[Any], zone: ZoneInfo
) -> ColumnElement[bool] | None:
    def midnight(day: date) -> datetime:
        return datetime.combine(day, time(), zone)

    if condition.op not in ("before", "after", "within_last"):
        return None
    [value] = condition.values
    try:
        if condition.op == "before":
            return column < midnight(date.fromisoformat(value))
        if condition.op == "after":
            return column >= midnight(date.fromisoformat(value) + timedelta(days=1))
        today = datetime.now(zone).date()
        return column >= midnight(today - timedelta(days=int(value)))
    except OverflowError:
        return None
