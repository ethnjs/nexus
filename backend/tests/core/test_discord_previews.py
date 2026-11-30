import pytest

from app.core.discord import previews
from app.core.discord.build import ARCHIVED_TARGET, Action, Plan, Target
from app.core.discord.previews import (
    NOTHING_TO_CHANGE,
    PreviewExpired,
    discord_summary,
    sign,
    verify,
)

BIG_ID = 1_560_569_782_195_978_320
PLAN = Plan(actions=[Action("Create", "Role: Judge")])
FOOTER = "Full list in NEXUS: http://nexus/settings\nHow this works: <http://docs/guide>"


def test_round_trip():
    token = sign(12, True, Target("role", BIG_ID), "d540713227571429376", PLAN)
    parsed = verify(token)
    assert parsed is not None
    assert (parsed.link_id, parsed.reset, parsed.target, parsed.actor) == (
        12,
        True,
        Target("role", BIG_ID),
        "d540713227571429376",
    )
    assert parsed.digest == PLAN.digest()


def test_digest_ignores_order_but_not_content():
    a, b = Action("Create", "Role: A"), Action("Create", "Role: B")
    assert Plan(actions=[a, b]).digest() == Plan(actions=[b, a]).digest()
    assert Plan(actions=[a]).digest() != Plan(actions=[a, b]).digest()
    assert Plan(actions=[a]).digest() != Plan(actions=[a], warnings=["Careful"]).digest()


def test_no_full_list_line_without_a_settings_url():
    text = discord_summary(PLAN, "Preview", None, "http://docs/guide")
    assert "Full list" not in text
    assert text.endswith("• Role: Judge\n\nHow this works: <http://docs/guide>")


def test_round_trip_of_delete_archived():
    parsed = verify(sign(3, True, ARCHIVED_TARGET, "d1", PLAN))
    assert parsed is not None and parsed.target == ARCHIVED_TARGET


def test_full_build_has_no_target():
    parsed = verify(sign(3, False, None, "u7", PLAN))
    assert parsed is not None and parsed.target is None and parsed.reset is False


@pytest.mark.parametrize(
    "change",
    [lambda t: t.replace("u7", "u8"), lambda t: t[:-1] + ("B" if t[-1] == "A" else "A")],
)
def test_tampering_is_rejected(change):
    assert verify(change(sign(3, False, None, "u7", PLAN))) is None


def test_garbage_is_rejected():
    assert verify("nonsense") is None


def test_expires_after_ten_minutes(monkeypatch):
    token = sign(3, False, None, "u7", PLAN)
    now = previews.time.time()
    monkeypatch.setattr(previews.time, "time", lambda: now + previews.EXPIRY_SECONDS + 1)
    with pytest.raises(PreviewExpired):
        verify(token)


def test_fits_in_a_discord_custom_id():
    token = sign(999_999, True, Target("channel", BIG_ID), f"d{BIG_ID}", PLAN)
    assert len("nexus:go:" + token) <= 100


def test_discord_summary_caps_each_group():
    plan = Plan(actions=[Action("Create", f"Role: {i}") for i in range(14)], warnings=["Careful"])
    text = discord_summary(plan, "Preview of /setup", "http://nexus/settings", "http://docs/guide")
    assert text.startswith("**Preview of /setup**")
    assert "• Role: 9" in text
    assert "• Role: 10" not in text
    assert "…and 4 more" in text
    assert "**Warnings**\n• Careful" in text
    assert text.endswith("…and 4 more\n\n" + FOOTER)


def test_discord_summary_says_when_theres_nothing_to_change():
    plan = Plan(warnings=["Careful"])
    text = discord_summary(plan, "Preview of /setup", "http://nexus/settings", "http://docs/guide")
    assert text.endswith(f"**Warnings**\n• Careful\n\n{NOTHING_TO_CHANGE}\n\n{FOOTER}")


@pytest.mark.parametrize("count", [1, 30, 300])
def test_without_a_full_list_it_shows_as_many_as_fit(count):
    plan = Plan(actions=[Action("Delete", f"#old-event-channel-{i}") for i in range(count)])
    text = discord_summary(plan, "Preview", None, "http://docs/guide")
    assert len(text) <= previews.DISCORD_MESSAGE_LIMIT
    assert text.endswith("\n\nHow this works: <http://docs/guide>")
    shown = text.count("• #old-event-channel-")
    if shown == count:
        assert "more" not in text
    else:
        assert f"• #old-event-channel-{shown - 1}\n…and {count - shown} more\n" in text
        # Nearly full: one more item wouldn't have fit beside "…and N more".
        assert len(text) + len(f"\n• #old-event-channel-{shown}") > previews.DISCORD_MESSAGE_LIMIT
    assert (shown == count) == (count <= 30)


def test_discord_summary_stays_under_the_message_limit():
    plan = Plan(actions=[Action(group, "x" * 150) for group in ("Create", "Adopt") * 10])
    text = discord_summary(plan, "Preview", "http://nexus/settings", "http://docs/guide")
    assert len(text) <= previews.DISCORD_MESSAGE_LIMIT
    assert text.endswith(FOOTER)
