"""Fabric agent collector: is the agent on the owner's PC online and current?

Presence and version come from Fabric's read-only `GET /api/v1/fleet/agents/`
(bearer `FLEET_FABRIC_TOKEN`). The agent reports `<version>+g<commit>`: the
package version of its checkout and that checkout's HEAD. The expected code
comes from GitHub `main` (read token): `agent/pyproject.toml`'s version and the
last commit touching each watched path. An agent is up to date when its version
matches and its commit contains those commits (compare: `ahead` or `identical`).
Pure function: tokens in, dict out.
"""

from __future__ import annotations

import base64
import re
import tomllib
from typing import Any
from urllib.parse import urlsplit

import requests

from .github import API, _session
from .http import SourceError, get_json

#: The agent imports `shared/` (protocol): a change there needs an update too.
WATCHED_PATHS = ("agent", "shared")
PYPROJECT = "agent/pyproject.toml"
BRANCH = "main"
UP_TO_DATE = {"ahead", "identical"}
STATUSES = {"offline", "connecting", "online", "busy", "error", "disabled"}
NAME_MAX = 120
MAX_AGENTS = 20
_VERSION_RE = re.compile(
    r"^(?P<version>[0-9][0-9A-Za-z.!-]{0,39})(?:\+g(?P<commit>[0-9a-f]{7,40}))?$"
)
_TIMESTAMP_RE = re.compile(r"^[0-9T:.+\-Z]{10,40}$")


def parse_agent_version(text: str) -> tuple[str | None, str | None]:
    """`0.1.0+g<hex>` → ("0.1.0", "<hex>"); anything unexpected → (None, None)."""
    match = _VERSION_RE.match(text or "")
    if match is None:
        return None, None
    return match["version"], match["commit"]


def _fabric_agents(url: str, token: str) -> list[dict[str, Any]]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise SourceError("FLEET_FABRIC_URL must be an https URL")
    session = requests.Session()
    session.headers.update(
        {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    )
    body = get_json(session, url.rstrip("/") + "/api/v1/fleet/agents/")
    agents = body.get("agents") if isinstance(body, dict) else None
    if not isinstance(agents, list):
        raise SourceError("Fabric answered without an agents list")
    return [_clean_agent(a) for a in agents[:MAX_AGENTS] if isinstance(a, dict)]


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _timestamp(value: Any) -> str | None:
    return value if isinstance(value, str) and _TIMESTAMP_RE.match(value) else None


def _clean_agent(raw: dict[str, Any]) -> dict[str, Any]:
    status = raw.get("status")
    return {
        "name": _text(raw.get("name"), NAME_MAX),
        "status": status if status in STATUSES else "unknown",
        "online": raw.get("online") is True,
        "version": _text(raw.get("version"), 64),
        "last_connected_at": _timestamp(raw.get("last_connected_at")),
        "last_activity_at": _timestamp(raw.get("last_activity_at")),
    }


def _expected(session, repo: str) -> dict[str, Any]:
    base = f"{API}/repos/{repo}"
    content = get_json(session, f"{base}/contents/{PYPROJECT}", params={"ref": BRANCH})
    try:
        raw = base64.b64decode(content["content"]).decode("utf-8")
        version = str(tomllib.loads(raw)["project"]["version"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SourceError(f"{PYPROJECT} has no readable version") from exc
    commits: dict[str, str] = {}
    for path in WATCHED_PATHS:
        found = get_json(
            session,
            f"{base}/commits",
            params={"sha": BRANCH, "path": path, "per_page": 1},
        )
        if not isinstance(found, list) or not found or "sha" not in found[0]:
            raise SourceError(f"no commit on {BRANCH} touches {path}/")
        commits[path] = str(found[0]["sha"])
    return {"repo": repo, "branch": BRANCH, "version": version, "commits": commits}


def _verdict(
    session, repo: str, expected: dict[str, Any], version: str, cache: dict
) -> tuple[bool | None, str, str | None]:
    """(up_to_date, reason, commit). up_to_date None = cannot tell."""
    own, commit = parse_agent_version(version)
    if own is None:
        return None, "unparsable", None
    if own != expected["version"]:
        return False, "version", commit
    if commit is None:
        return None, "no_commit", None
    for base in expected["commits"].values():
        key = (base, commit)
        if key not in cache:
            # per_page=1: only `status` is read, not the commit/file lists.
            body = get_json(
                session,
                f"{API}/repos/{repo}/compare/{base}...{commit}",
                params={"per_page": 1},
                allow_404=True,
            )
            cache[key] = body.get("status") if isinstance(body, dict) else None
        status = cache[key]
        if status is None:
            # Not on GitHub (unpushed local commit, or a mistyped one).
            return None, "unknown_commit", commit
        if status not in UP_TO_DATE:
            return False, "behind", commit
    return True, "", commit


def collect_fabric_agent(
    *, url: str, token: str, github_token: str, repo: str
) -> dict[str, Any]:
    agents = _fabric_agents(url, token)
    session = _session(github_token)
    expected = _expected(session, repo)
    cache: dict = {}
    out = []
    for agent in agents:
        up_to_date, reason, commit = _verdict(
            session, repo, expected, agent["version"], cache
        )
        out.append(
            {**agent, "commit": commit, "up_to_date": up_to_date, "reason": reason}
        )
    return {"expected": expected, "agents": out}
