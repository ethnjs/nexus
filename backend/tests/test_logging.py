import logging
import sys

import pytest

from app.core.config import get_settings
from app.main import DISCORD_RECONNECT, QuietReconnects, _configure_logging


def _record(msg: str, args: tuple, exc: Exception) -> logging.LogRecord:
    try:
        raise exc
    except Exception:
        info = sys.exc_info()
    return logging.LogRecord("discord.client", logging.ERROR, __file__, 1, msg, args, info)


def test_a_gateway_reconnect_is_one_warning_line():
    exc = OSError("Cannot connect to host gateway.discord.gg:443 [getaddrinfo failed]")
    record = _record(DISCORD_RECONNECT, (0.39,), exc)
    assert QuietReconnects().filter(record)
    assert (record.levelno, record.levelname, record.exc_info) == (logging.WARNING, "WARNING", None)
    assert logging.Formatter().format(record) == (
        "Lost the Discord gateway connection (OSError: Cannot connect to host "
        "gateway.discord.gg:443 [getaddrinfo failed]); reconnecting in 0.39s"
    )


def test_a_reason_without_a_message_names_the_exception():
    record = _record(DISCORD_RECONNECT, (1.5,), TimeoutError())
    QuietReconnects().filter(record)
    assert record.getMessage() == (
        "Lost the Discord gateway connection (TimeoutError); reconnecting in 1.50s"
    )


def test_other_errors_keep_their_traceback():
    record = _record("Something else broke", (), ValueError("bad"))
    assert QuietReconnects().filter(record)
    assert record.levelno == logging.ERROR
    assert "Traceback" in logging.Formatter().format(record)


# Echo off, SQLAlchemy adds no handler, so stopping propagation would drop its warnings from the
# shared format.
@pytest.mark.parametrize("echo", [False, True])
def test_engine_logs_stop_propagating_only_while_sql_echo_is_on(monkeypatch, echo):
    monkeypatch.setattr(get_settings(), "sql_echo", echo)
    # _configure_logging changes these process-wide loggers; restore them after the test.
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(logging.getLogger("discord.client"), "filters", [])
    engine = logging.getLogger("sqlalchemy.engine.Engine")
    monkeypatch.setattr(engine, "propagate", True)
    # setLevel, unlike assigning the attribute, also clears the loggers' cached levels.
    names = ("app", "discord", "alembic.runtime.migration")
    levels = {name: logging.getLogger(name).level for name in names}
    try:
        _configure_logging()
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)
    assert engine.propagate is not echo
