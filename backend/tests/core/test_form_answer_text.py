import pytest

from app.core.form import answer_text, snapshot_answer_value
from app.models.models import FormField

OPTIONS = [
    {"option_id": "a", "value": "1", "label": "Day 1"},
    {"option_id": "b", "value": "2", "label": "Day 2"},
    {"option_id": "o", "value": "other", "label": "Other", "is_other": True},
]
GRID = {
    "rows": [{"option_id": "r1", "label": "Morning"}, {"option_id": "r2", "label": "Evening"}],
    "columns": [
        {"option_id": "c1", "value": "yes", "label": "Yes"},
        {"option_id": "c2", "value": "no", "label": "No"},
    ],
}


@pytest.mark.parametrize(
    ("question_type", "config", "submitted", "expected"),
    [
        ("short_text", {}, " hi ", "hi"),
        ("short_text", {}, "  ", None),
        ("short_text", {}, None, None),
        ("acknowledgment", {}, True, "Yes"),
        ("single_select_radio", {"options": OPTIONS}, "a", "Day 1"),
        ("single_select_radio", {"options": OPTIONS}, {"option_id": "o", "text": "Fri"}, "Fri"),
        # In the question's order, not the order they were picked.
        ("multi_select_checkbox", {"options": OPTIONS}, ["b", "a"], "Day 1, Day 2"),
        ("multi_select_checkbox", {"options": OPTIONS}, [], None),
        ("ranked_choice", {"options": OPTIONS}, {"2": "a", "1": "b"}, "1. Day 2, 2. Day 1"),
        ("grid_single", GRID, {"r2": "c1", "r1": "c2"}, "Morning: No; Evening: Yes"),
        ("grid_multiple", GRID, {"r1": ["c2", "c1"], "r2": []}, "Morning: Yes, No"),
    ],
)
def test_answer_text(question_type, config, submitted, expected):
    field = FormField(question_type=question_type, config=config)
    assert answer_text(field, snapshot_answer_value(field, submitted)) == expected


def test_answer_text_keeps_the_label_an_option_had():
    field = FormField(question_type="multi_select_checkbox", config={"options": OPTIONS})
    assert answer_text(field, [{"option_id": "a", "value": "1", "label": "Saturday"}]) == "Saturday"
    # Older availability answers hold a bare id.
    assert answer_text(field, ["a"]) == "Day 1"
