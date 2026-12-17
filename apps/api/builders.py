"""Bodies of the read endpoints, shared by the SPA views and the agent views.

One source of truth: `apps/api/views.py` (JWT, the SPA) and
`apps/api/agent_views.py` (read token, Claude) both return these dicts, so no
field is ever computed twice.
"""

from __future__ import annotations

from typing import Any

from django.http import Http404
from django.utils import timezone

from apps.collect import store
from apps.inventory.loader import Site, load_inventory
from apps.inventory.models import App

from . import status
from .backups import backups_health
from .deadline_views import deadline_counts
from .updates import group_updates

SITE_SOURCES = ("health", "github", "sentry", "deps")


def subjects_for(site: Site, source: str) -> list[str]:
    if source == "health":
        return list(site.vhosts)
    if source == "github":
        return list(site.repos)
    if source == "sentry":
        return list(site.sentry_projects)
    return [*site.python_locks, *site.npm_locks]


def _iso(snapshot: Any) -> str | None:
    return snapshot.collected_at.isoformat() if snapshot else None


def _backups(now: Any) -> dict[str, Any]:
    good = store.latest_ok("box", "box")
    return backups_health(good.data.get("backups") if good else None, now)


def _subject_view(source: str, subject: str) -> dict[str, Any]:
    latest = store.latest(source, subject)
    good = store.latest_ok(source, subject)
    return {
        "data": good.data if good else None,
        "collected_at": _iso(good),
        "ok": latest.ok if latest else None,
        "error": latest.error if latest else "",
    }


def build_overview() -> dict[str, Any]:
    now = timezone.now()
    sites = []
    for site in load_inventory():
        cells = {s: status.cell(s, subjects_for(site, s), now) for s in SITE_SOURCES}
        sites.append({"slug": site.slug, "deployed": site.deployed, "cells": cells})
    sites.sort(key=lambda s: (status.worst_rank(s["cells"]), s["slug"]))
    return {
        "generated_at": now.isoformat(),
        "box": {"box": status.cell("box", ["box"], now)},
        "deadlines": deadline_counts(),
        "backups": {"state": _backups(now)["state"]},
        "sites": sites,
    }


def build_updates(scope: str = "shared") -> dict[str, Any]:
    """`scope="all"`: updates of any app; otherwise only those shared by 2+ apps."""
    min_sites = 1 if scope == "all" else 2
    sites = load_inventory()
    locks = [lock for site in sites for lock in subjects_for(site, "deps")]
    repos = [repo for site in sites for repo in site.repos]
    deps = {k: v.data for k, v in store.latest_ok_many("deps", locks).items()}
    github = store.latest_ok_many("github", repos)
    alerts = {k: v.data.get("dependabot_alerts") or [] for k, v in github.items()}
    prs = {k: v.data.get("prs") or [] for k, v in github.items()}
    issues = {k: v.data.get("issues") or [] for k, v in github.items()}
    return {
        "generated_at": timezone.now().isoformat(),
        "groups": group_updates(sites, deps, alerts, prs, issues, min_sites=min_sites),
    }


def build_site(slug: str) -> dict[str, Any]:
    # An archived app still answers, so its history stays readable.
    app = App.objects.filter(slug=slug).first()
    if app is None:
        raise Http404
    site = app.to_site()
    now = timezone.now()
    sources: dict[str, Any] = {}
    for source in SITE_SOURCES:
        subjects = subjects_for(site, source)
        sources[source] = {
            "cell": status.cell(source, subjects, now),
            "items": {s: _subject_view(source, s) for s in subjects},
        }
    return {
        "slug": site.slug,
        "archived": app.archived,
        "repos": list(site.repos),
        "vhosts": list(site.vhosts),
        "deployed": site.deployed,
        "actions_allowed": site.actions_allowed,
        "sources": sources,
    }


def build_box() -> dict[str, Any]:
    now = timezone.now()
    return {
        "cell": status.cell("box", ["box"], now),
        "backups": _backups(now),
        **_subject_view("box", "box"),
    }


def build_fabric_agent() -> dict[str, Any]:
    return {
        "cell": status.cell("agent", ["fabric"], timezone.now()),
        **_subject_view("agent", "fabric"),
    }
