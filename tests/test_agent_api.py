from __future__ import annotations

from typing import Any, cast

import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.api.builders import build_updates
from apps.api_auth.models import ReadToken
from apps.api_auth.read_token import issue

SNAPSHOT = "/api/v1/agent/snapshot/"


def _rate() -> int:
    """DRF freezes THROTTLE_RATES at import: test the configured limit."""
    rates = cast(dict[str, str], settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"])
    return int(rates["agent"].split("/")[0])


@pytest.fixture
def raw(db: Any) -> str:
    cache.clear()
    return issue("claude")[1]


def _local(token: str | None, remote: str = "127.0.0.1", **extra: str) -> APIClient:
    c = APIClient(REMOTE_ADDR=remote, **extra)
    if token is not None:
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return c


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k != "generated_at"}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


@pytest.mark.django_db
def test_snapshot_ok(raw: str, inventory: None) -> None:
    resp = _local(raw).get(SNAPSHOT)
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"generated_at", "overview", "updates", "box", "fabric_agent"}
    assert _strip(body["updates"]) == _strip(build_updates("all"))


@pytest.mark.django_db
def test_agent_site_ok(raw: str, inventory: None) -> None:
    resp = _local(raw).get("/api/v1/agent/sites/alpha/")
    assert resp.status_code == 200 and resp.json()["slug"] == "alpha"


@pytest.mark.django_db
def test_agent_site_unknown_slug_404(raw: str, inventory: None) -> None:
    assert _local(raw).get("/api/v1/agent/sites/nope/").status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case", ["none", "unknown", "revoked", "remote", "xff", "x-real-ip"]
)
def test_agent_refusals_are_404(raw: str, inventory: None, case: str) -> None:
    client = {
        "none": lambda: _local(None),
        "unknown": lambda: _local("fleetro_nope"),
        "revoked": lambda: _local(raw),
        "remote": lambda: _local(raw, "203.0.113.9"),
        "xff": lambda: _local(raw, HTTP_X_FORWARDED_FOR="127.0.0.1"),
        "x-real-ip": lambda: _local(raw, HTTP_X_REAL_IP="127.0.0.1"),
    }[case]()
    if case == "revoked":
        ReadToken.objects.update(revoked_at=timezone.now())
    resp = client.get(SNAPSHOT)
    assert resp.status_code == 404
    assert "WWW-Authenticate" not in resp


@pytest.mark.django_db
def test_operator_jwt_refused_on_agent(auth_client: APIClient, inventory: None) -> None:
    auth_client.defaults["REMOTE_ADDR"] = "127.0.0.1"
    assert auth_client.get(SNAPSHOT).status_code == 404


@pytest.mark.django_db
def test_read_token_rejected_on_spa_view(raw: str, inventory: None) -> None:
    assert _local(raw).get("/api/v1/overview/").status_code == 401


@pytest.mark.django_db
def test_agent_throttled(raw: str, inventory: None) -> None:
    client = _local(raw)
    codes = [client.get(SNAPSHOT).status_code for _ in range(_rate() + 1)]
    assert codes == [200] * _rate() + [429]


@pytest.mark.django_db
def test_refused_calls_do_not_throttle_or_touch_last_used(
    raw: str, inventory: None
) -> None:
    for _ in range(_rate() + 1):
        assert _local("fleetro_nope").get(SNAPSHOT).status_code == 404
        assert _local(raw, "10.0.0.5").get(SNAPSHOT).status_code == 404
    assert ReadToken.objects.get(name="claude").last_used_at is None
    assert _local(raw).get(SNAPSHOT).status_code == 200
    assert ReadToken.objects.get(name="claude").last_used_at is not None


@pytest.mark.django_db
def test_agent_is_get_only(raw: str, inventory: None) -> None:
    assert _local(raw).post(SNAPSHOT).status_code == 405
