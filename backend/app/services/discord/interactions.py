"""Discord's interaction protocol: request signatures and response shapes."""

import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PING = 1
APPLICATION_COMMAND = 2
MESSAGE_COMPONENT = 3
MODAL_SUBMIT = 5

PONG = 1
CHANNEL_MESSAGE = 4
DEFERRED_CHANNEL_MESSAGE = 5
DEFERRED_UPDATE_MESSAGE = 6
UPDATE_MESSAGE = 7
MODAL = 9

EPHEMERAL = 1 << 6
# A message laid out in components (containers, text displays) instead of content and embeds.
COMPONENTS_V2 = 1 << 15
ACTION_ROW = 1
BUTTON = 2
STRING_SELECT = 3
TEXT_INPUT = 4
TEXT_DISPLAY = 10
SEPARATOR = 14
CONTAINER = 17
LABEL = 18
PRIMARY_STYLE = 1
SECONDARY_STYLE = 2
SUCCESS_STYLE = 3
DANGER_STYLE = 4
LINK_STYLE = 5

MAX_TIMESTAMP_SKEW_SECONDS = 300


def signature_is_valid(public_key: str, signature: str, timestamp: str, body: bytes) -> bool:
    """Discord signs the timestamp plus the exact request bytes with Ed25519."""
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))
        key.verify(bytes.fromhex(signature), timestamp.encode() + body)
    except (ValueError, InvalidSignature):
        return False
    return True


def timestamp_is_fresh(timestamp: str) -> bool:
    """Whether the signed `X-Signature-Timestamp` is recent, so a captured request can't be
    replayed later."""
    try:
        return abs(time.time() - int(timestamp)) <= MAX_TIMESTAMP_SKEW_SECONDS
    except ValueError:
        return False


def link_button(label: str, url: str) -> dict[str, Any]:
    return {
        "type": ACTION_ROW,
        "components": [{"type": BUTTON, "style": LINK_STYLE, "label": label, "url": url}],
    }


def reply(content: str, *, components: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """An ephemeral message only the person who ran the command or clicked can see."""
    data: dict[str, Any] = {
        "content": content,
        "flags": EPHEMERAL,
        "allowed_mentions": {"parse": []},
    }
    if components:
        data["components"] = components
    return {"type": CHANNEL_MESSAGE, "data": data}


def button(label: str, custom_id: str, style: int = PRIMARY_STYLE) -> dict[str, Any]:
    return {"type": BUTTON, "style": style, "label": label, "custom_id": custom_id}


def row(*buttons: dict[str, Any]) -> dict[str, Any]:
    return {"type": ACTION_ROW, "components": list(buttons)}


def container(components: list[dict[str, Any]], accent_color: int) -> dict[str, Any]:
    """A box with a colored edge, for COMPONENTS_V2 messages."""
    return {"type": CONTAINER, "accent_color": accent_color, "components": components}


def text_display(content: str) -> dict[str, Any]:
    return {"type": TEXT_DISPLAY, "content": content}


def separator() -> dict[str, Any]:
    return {"type": SEPARATOR}


def deferred_reply() -> dict[str, Any]:
    """Discord's "thinking...", for answers that take longer than its 3 seconds. The real answer
    is an edit through the interaction token."""
    return {"type": DEFERRED_CHANNEL_MESSAGE, "data": {"flags": EPHEMERAL}}


def update(content: str, components: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Replaces the message a clicked button sits on."""
    return {
        "type": UPDATE_MESSAGE,
        "data": {
            "content": content,
            "components": components or [],
            "allowed_mentions": {"parse": []},
        },
    }


def deferred_update() -> dict[str, Any]:
    """Acknowledges a click without changing the message; any change is made later through the
    REST API."""
    return {"type": DEFERRED_UPDATE_MESSAGE}


def modal(custom_id: str, title: str, fields: list[dict[str, Any]]) -> dict[str, Any]:
    """A form, opened in answer to a command or click (not to another form)."""
    return {
        "type": MODAL,
        "data": {"custom_id": custom_id, "title": title, "components": fields},
    }


def labeled(
    label: str, component: dict[str, Any], *, description: str | None = None
) -> dict[str, Any]:
    field: dict[str, Any] = {"type": LABEL, "label": label, "component": component}
    if description:
        field["description"] = description
    return field


def string_select(custom_id: str, options: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": STRING_SELECT, "custom_id": custom_id, "options": options}


def text_input(
    custom_id: str, *, max_length: int, paragraph: bool = False, value: str | None = None
) -> dict[str, Any]:
    field: dict[str, Any] = {
        "type": TEXT_INPUT,
        "custom_id": custom_id,
        "style": 2 if paragraph else 1,
        "max_length": max_length,
    }
    if value:
        field["value"] = value
    return field


def form_values(data: dict[str, Any]) -> dict[str, str | None]:
    """A submitted form's answers by custom_id: a select's one choice, or an input's text."""
    values: dict[str, str | None] = {}
    for field in data.get("components", []):
        component = field.get("component", {})
        if "values" in component:
            values[component["custom_id"]] = next(iter(component["values"]), None)
        elif "custom_id" in component:
            values[component["custom_id"]] = component.get("value")
    return values
