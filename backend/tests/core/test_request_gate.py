import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from httpx2 import Response

from app.core.config import get_settings
from app.core.request_gate import MAX_REQUEST_BYTES
from app.core.security import api_key_valid

TABS = "/tournaments/1/imports/tabs/"


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "api_key", "secret")
    return "secret"


def _post_unparseable_form(client: TestClient, headers: dict[str, str]) -> Response:
    # Multipart with no boundary: once FastAPI parses it, the request fails with a 400.
    return client.post(
        TABS, content=b"x", headers={"Content-Type": "multipart/form-data", **headers}
    )


def test_without_the_key_the_body_is_never_parsed(client, api_key):
    for headers in ({}, {"X-API-Key": "wrong"}):
        res = _post_unparseable_form(client, headers)
        assert res.status_code == 403
        assert res.json() == {"detail": "Invalid or missing API key."}
    assert _post_unparseable_form(client, {"X-API-Key": api_key}).status_code == 400
    # Past the gate, the route's own auth still applies.
    assert client.get("/users/me/", headers={"X-API-Key": api_key}).status_code == 401
    assert client.get("/no/such/path/").status_code == 403


def test_public_paths_and_preflights_need_no_key_and_refusals_carry_cors(client, api_key):
    from app.main import DEV_DOCS, PUBLIC_PATHS

    docs = {"/docs", "/docs/oauth2-redirect", "/reference"} if DEV_DOCS else set()
    assert (
        PUBLIC_PATHS
        == {"/openapi.json", "/health", "/discord/interactions/", "/webhooks/ses/"} | docs
    )
    for path in PUBLIC_PATHS:
        assert client.get(path).status_code != 403, path
    preflight = client.options(
        "/users/me/",
        headers={"Origin": "https://nexus.socalscioly.org", "Access-Control-Request-Method": "GET"},
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "https://nexus.socalscioly.org"
    # Not a preflight, so it needs the key, and the refusal is readable from an allowed origin.
    refused = client.options("/users/me/", headers={"Origin": "https://nexus.socalscioly.org"})
    assert refused.status_code == 403
    assert refused.headers["access-control-allow-origin"] == "https://nexus.socalscioly.org"


def test_a_public_route_cannot_take_path_parameters():
    from app.main import include_public_router

    router = APIRouter()
    router.get("/things/{thing_id}/")(lambda thing_id: None)
    with pytest.raises(RuntimeError, match="path parameter"):
        include_public_router(router)


@pytest.mark.parametrize("key", [None, "secret"])
def test_an_oversized_body_is_refused_before_it_is_read(client, api_key, key):
    headers = {"X-API-Key": key} if key else {}
    res = client.post(TABS, content=b"x" * (MAX_REQUEST_BYTES + 1), headers=headers)
    assert res.status_code == 413
    assert res.json() == {"detail": "The file is larger than 4 MB."}


def test_an_oversized_chunked_body_is_cut_off(client):
    def body():
        yield (
            b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.xlsx"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n"
        )
        for _ in range(MAX_REQUEST_BYTES // (1024 * 1024) + 1):
            yield b"x" * 1024 * 1024

    res = client.post(
        TABS, content=body(), headers={"Content-Type": "multipart/form-data; boundary=b"}
    )
    assert res.status_code == 413
    assert res.json() == {"detail": "The file is larger than 4 MB."}


@pytest.mark.parametrize(
    ("app_env", "configured", "sent", "valid"),
    [
        ("development", "", None, True),
        ("test", "", "anything", True),
        ("production", "", None, False),
        ("production", "", "", False),
        ("preview", "", "anything", False),
        ("production", "secret", "secret", True),
        ("production", "secret", "wrong", False),
        ("development", "secret", None, False),
    ],
)
def test_api_key_valid(monkeypatch, app_env, configured, sent, valid):
    monkeypatch.setattr(get_settings(), "app_env", app_env)
    monkeypatch.setattr(get_settings(), "api_key", configured)
    assert api_key_valid(sent) is valid
