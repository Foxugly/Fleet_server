"""Values the inventory form offers, read from GitHub and Sentry (cached).

A failing or unconfigured source never fails the request: its lists come back
empty and its fields are named in `unavailable`. The server keeps validating
writes with `clean_app`: a stored value missing here stays valid.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from django.conf import settings
from django.core.cache import cache

from apps.collect.sources import github, sentry
from apps.collect.sources.http import SourceError
from apps.inventory.validation import (
    REPO_RE,
    SENTRY_RE,
    _bad_lock_path,
)

logger = logging.getLogger(__name__)

TTL = 600
KEY = "fleet:choices:"
LOCK_FIELDS = ("python_locks", "npm_locks")


def _cached(key: str, fetch: Callable[[], Any]) -> Any:
    """Cached value, else fetch and cache it. Failures are not cached."""
    value = cache.get(KEY + key)
    if value is None:
        value = fetch()
        cache.set(KEY + key, value, TTL)
    return value


def _failed(source: str, exc: Exception) -> None:
    if isinstance(exc, SourceError):
        logger.warning("choices: %s unavailable: %s", source, exc)
    else:
        logger.exception("choices: %s failed", source)


def _repos() -> list[str] | None:
    token = settings.FLEET_GITHUB_READ_TOKEN
    if not token:
        return None
    try:
        repos = _cached("repos", lambda: github.list_repos(token=token))
    except Exception as exc:  # noqa: BLE001 - a source must never 500 the form
        _failed("github repos", exc)
        return None
    return [r for r in repos if REPO_RE.match(r)]


def _sentry_projects() -> list[str] | None:
    token = settings.FLEET_SENTRY_TOKEN
    if not token:
        return None
    try:
        projects = _cached(
            "sentry",
            lambda: sentry.list_projects(
                token=token,
                org=settings.FLEET_SENTRY_ORG,
                api=settings.FLEET_SENTRY_API,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        _failed("sentry projects", exc)
        return None
    return [p for p in projects if SENTRY_RE.match(p)]


def _valid_lock(ref: str) -> bool:
    return not _bad_lock_path(ref.partition(":")[2])


def _locks(repos: Iterable[str]) -> dict[str, list[str]] | None:
    token = settings.FLEET_GITHUB_READ_TOKEN
    if not token:
        return None
    out: dict[str, list[str]] = {"python": [], "npm": []}
    for repo in repos:  # validated against REPO_RE by the caller
        try:
            found = _cached(
                f"tree:{repo}", lambda r=repo: github.list_lock_files(r, token=token)
            )
        except Exception as exc:  # noqa: BLE001
            _failed(f"github tree of {repo}", exc)
            return None
        for kind in out:
            out[kind].extend(ref for ref in found[kind] if _valid_lock(ref))
    return {k: sorted(set(v)) for k, v in out.items()}


def app_choices(repos: list[str]) -> dict[str, list[str]]:
    """The form's choices; lock files only for `repos` (already validated)."""
    unavailable: list[str] = []
    body: dict[str, list[str]] = {}
    for field, values in (("repos", _repos()), ("sentry_projects", _sentry_projects())):
        body[field] = values or []
        if values is None:
            unavailable.append(field)
    locks = _locks(repos)
    if locks is None:
        unavailable.extend(LOCK_FIELDS)
        locks = {"python": [], "npm": []}
    body["python_locks"] = locks["python"]
    body["npm_locks"] = locks["npm"]
    body["unavailable"] = unavailable
    return body
