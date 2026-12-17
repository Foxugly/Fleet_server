from __future__ import annotations

import hashlib
import io
import re

import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from rest_framework.test import APIClient

from apps.api_auth.models import ReadToken


def _run(*args: str) -> tuple[str, str]:
    out, err = io.StringIO(), io.StringIO()
    call_command("read_token", *args, stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


@pytest.mark.django_db
def test_create_prints_token_once_and_stores_hash() -> None:
    out, err = _run("create", "claude")
    raw = out.strip()
    assert raw.startswith("fleetro_") and "\n" not in raw
    assert "once" in err
    token = ReadToken.objects.get(name="claude")
    assert token.token_hash == hashlib.sha256(raw.encode()).hexdigest()


@pytest.mark.django_db
def test_create_header_format() -> None:
    out, err = _run("create", "claude", "--header")
    assert re.fullmatch(
        r"Authorization: Bearer fleetro_[A-Za-z0-9_-]{43}\n"
        r"Host: fleet-api\.foxugly\.com\n"
        r"X-Forwarded-Proto: https\n",
        out,
    )


@pytest.mark.django_db
@override_settings(
    DEBUG=False,
    ALLOWED_HOSTS=["fleet-api.foxugly.com"],
    SECURE_SSL_REDIRECT=True,
    SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
)
def test_header_file_works_under_prod_settings(inventory: None) -> None:
    """The documented `curl -H @file http://127.0.0.1:8014/...` with PROD settings:
    without Host and X-Forwarded-Proto, Django answers 400 (DisallowedHost) or
    301 (SSL redirect) before the view."""
    cache.clear()
    out, _ = _run("create", "claude", "--header")
    meta = {"REMOTE_ADDR": "127.0.0.1"}
    for line in out.splitlines():
        key, value = line.split(": ", 1)
        meta["HTTP_" + key.upper().replace("-", "_")] = value
    resp = Client(**meta).get("/api/v1/agent/snapshot/")
    assert resp.status_code == 200, resp.status_code


@pytest.mark.django_db
def test_create_duplicate_active_name_fails() -> None:
    _run("create", "claude")
    with pytest.raises(CommandError):
        _run("create", "claude")
    assert ReadToken.objects.count() == 1


@pytest.mark.django_db
def test_create_after_revoke_reuses_name() -> None:
    _run("create", "claude")
    old = ReadToken.objects.get(name="claude")
    _run("revoke", "claude")
    _run("create", "claude")
    old.refresh_from_db()
    assert old.name == f"claude-revoked-{old.pk}" and not old.active
    assert ReadToken.objects.get(name="claude").active


@pytest.mark.django_db
def test_list_never_shows_token_or_hash() -> None:
    raw = _run("create", "claude")[0].strip()
    digest = ReadToken.objects.get(name="claude").token_hash
    out, _ = _run("list")
    assert "claude" in out
    assert raw not in out and digest not in out


@pytest.mark.django_db
def test_revoke_cuts_access(inventory: None) -> None:
    cache.clear()
    raw = _run("create", "claude")[0].strip()
    client = APIClient(REMOTE_ADDR="127.0.0.1", HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert client.get("/api/v1/agent/snapshot/").status_code == 200
    _run("revoke", "claude")
    assert client.get("/api/v1/agent/snapshot/").status_code == 404


@pytest.mark.django_db
def test_revoke_unknown_fails() -> None:
    with pytest.raises(CommandError):
        _run("revoke", "nope")
