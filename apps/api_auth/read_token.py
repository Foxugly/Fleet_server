"""Read token for Claude: local-only bearer auth of the `agent/` views.

Every refusal returns None (never an exception): with `AgentView`'s permission
check this makes the endpoint answer 404 to anyone without a valid token on the
box itself. The raw token is never logged.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from typing import Any

from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.request import Request

from .models import ReadToken

LOGGER = logging.getLogger(__name__)

TOKEN_PREFIX = "fleetro_"
LOOPBACK = frozenset({"127.0.0.1", "::1"})
# nginx always sets these; a curl run on the box does not.
PROXY_HEADERS = ("HTTP_X_FORWARDED_FOR", "HTTP_X_REAL_IP")


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def issue(name: str) -> tuple[ReadToken, str]:
    """Create a token named `name`; the raw value is returned once, never stored."""
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return ReadToken.objects.create(name=name, token_hash=hash_token(raw)), raw


class ReadTokenUser:
    """The `request.user` of an accepted agent call (no Django user behind it)."""

    is_authenticated = True
    is_anonymous = False
    is_active = True

    def __init__(self, token: ReadToken) -> None:
        self.token = token
        self.pk = f"readtoken:{token.pk}"

    def __str__(self) -> str:
        return f"read token {self.token.name}"


class ReadTokenAuthentication(BaseAuthentication):
    def authenticate(self, request: Request) -> tuple[ReadTokenUser, ReadToken] | None:
        meta = request.META
        path = request.path
        reason = self._local_refusal(meta)
        if reason:
            return self._refuse(reason, path)
        parts = meta.get("HTTP_AUTHORIZATION", "").split()
        if len(parts) != 2 or parts[0] != "Bearer":
            return self._refuse("no bearer token", path)
        digest = hash_token(parts[1])
        token = ReadToken.objects.filter(token_hash=digest).first()
        if token is None or not hmac.compare_digest(token.token_hash, digest):
            return self._refuse("unknown token", path)
        if not token.active:
            return self._refuse(f"revoked token {token.name}", path)
        token.last_used_at = timezone.now()
        token.save(update_fields=["last_used_at"])
        LOGGER.info("agent read: token=%s path=%s", token.name, path)
        return ReadTokenUser(token), token

    def authenticate_header(self, request: Request) -> str:
        return "Bearer"

    @staticmethod
    def _local_refusal(meta: dict[str, Any]) -> str:
        if meta.get("REMOTE_ADDR") not in LOOPBACK:
            return "not local"
        if any(h in meta for h in PROXY_HEADERS):
            return "proxied"
        return ""

    @staticmethod
    def _refuse(reason: str, path: str) -> None:
        LOGGER.warning("agent read refused: %s path=%s", reason, path)
        return None
