from __future__ import annotations

import hashlib
import logging
from typing import Any

import pytest
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.api_auth.models import ReadToken
from apps.api_auth.read_token import ReadTokenAuthentication, issue

PATH = "/api/v1/agent/snapshot/"


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture, monkeypatch: Any) -> Any:
    # The "apps" logger does not propagate (settings.LOGGING); caplog listens on root.
    monkeypatch.setattr(logging.getLogger("apps"), "propagate", True)
    caplog.set_level(logging.INFO, logger="apps.api_auth.read_token")
    return caplog


def _auth(remote: str = "127.0.0.1", **headers: str) -> Any:
    req = APIRequestFactory().get(PATH, REMOTE_ADDR=remote, **headers)
    return ReadTokenAuthentication().authenticate(Request(req))


@pytest.mark.django_db
@pytest.mark.parametrize("remote", ["127.0.0.1", "::1"])
def test_valid_token_from_loopback(remote: str) -> None:
    _, raw = issue("claude")
    result = _auth(remote, HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert result is not None
    user, token = result
    assert user.is_authenticated
    assert user.token.name == "claude"
    assert token.name == "claude"
    assert ReadToken.objects.get(name="claude").last_used_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    [
        "no-header",
        "empty-bearer",
        "basic",
        "two-words",
        "unknown",
        "revoked",
        "remote",
        "mapped-v4",
        "xff",
        "x-real-ip",
    ],
)
def test_refused_returns_none(case: str) -> None:
    token, raw = issue("claude")
    good = f"Bearer {raw}"
    remote = "127.0.0.1"
    headers: dict[str, str] = {"HTTP_AUTHORIZATION": good}
    if case == "no-header":
        headers = {}
    elif case == "empty-bearer":
        headers["HTTP_AUTHORIZATION"] = "Bearer "
    elif case == "basic":
        headers["HTTP_AUTHORIZATION"] = "Basic abc"
    elif case == "two-words":
        headers["HTTP_AUTHORIZATION"] = f"Bearer {raw} extra"
    elif case == "unknown":
        headers["HTTP_AUTHORIZATION"] = "Bearer fleetro_unknown"
    elif case == "revoked":
        from django.utils import timezone

        token.revoked_at = timezone.now()
        token.save()
    elif case == "remote":
        remote = "10.0.0.5"
    elif case == "mapped-v4":
        remote = "::ffff:127.0.0.1"
    elif case == "xff":
        headers["HTTP_X_FORWARDED_FOR"] = "127.0.0.1"
    elif case == "x-real-ip":
        headers["HTTP_X_REAL_IP"] = "127.0.0.1"
    assert _auth(remote, **headers) is None
    assert ReadToken.objects.get(pk=token.pk).last_used_at is None


@pytest.mark.django_db
def test_token_never_logged(logs: pytest.LogCaptureFixture) -> None:
    _, raw = issue("claude")
    assert _auth(HTTP_AUTHORIZATION=f"Bearer {raw}") is not None
    assert f"agent read: token=claude path={PATH}" in logs.text
    assert _auth("10.0.0.5", HTTP_AUTHORIZATION=f"Bearer {raw}") is None
    assert _auth(HTTP_AUTHORIZATION=f"Bearer {raw}x") is None
    assert len(logs.records) == 3
    assert raw not in logs.text


@pytest.mark.django_db
def test_issue_stores_only_hash() -> None:
    token, raw = issue("claude")
    assert raw.startswith("fleetro_")
    assert len(raw) == len("fleetro_") + 43
    assert token.token_hash == hashlib.sha256(raw.encode()).hexdigest()
    row = ReadToken.objects.filter(pk=token.pk).values().get()
    assert all(raw not in str(v) for v in row.values())
